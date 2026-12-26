# -*- coding: utf-8 -*-
"""A boxed merge suite leaves nothing, however it ends (`box.suite`: a pid namespace of its own): no process, one that made a session of
its own included, and so not its private /tmp either. Real boxes, a stand-in for the suite."""
import os
import shlex
import signal
import subprocess
import sys
import threading
import time

import pytest

import test_ccbridge
from box_world import cfg, real_box, world  # noqa: F401  (world: a fixture)
from ccbridge import box, jobs, mergeq_patch

pytestmark = real_box
# 300 files in /tmp, then a child in a session of its own whose parent has ended (no walk down from the suite finds it); it says when it runs
SUITE = """import os, subprocess, sys, time
for i in range(300):
    open('/tmp/f%d' % i, 'w').close()
child = "import sys, time; open('up', 'w').close(); time.sleep(600)"
start = "import subprocess, sys; subprocess.Popen([sys.executable, '-c'] + sys.argv[1:], start_new_session=True)"
subprocess.run([sys.executable, '-c', start, child, sys.argv[1]], check=True,
               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while not os.path.exists('up'):
    time.sleep(0.02)
print('session', os.getsid(0) == os.getpid() == os.getpgid(0), os.getpid(), flush=True)
"""
LONG = SUITE + "time.sleep(600)\n"


def until(what, seconds=30):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        time.sleep(0.02)
    return what()


class Suite:
    def __init__(self, w, tmp_path):
        self.wt, self.out, self.mark = w.wt, tmp_path / "suite.log", f"detached-{os.getpid()}-{time.monotonic_ns()}"
        self.held = []

    def cmd(self, script):
        self.wt.joinpath("stand_in.py").write_text(script)
        return shlex.join([box.PYTHON, "stand_in.py", self.mark])

    def left(self):
        """This machine's processes that carry the mark, the detached child's too: {pid: its mount namespace}."""
        got = {}
        for d in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{d}/cmdline", "rb") as fh:
                    if self.mark.encode() in fh.read():
                        got[int(d)] = os.readlink(f"/proc/{d}/ns/mnt")
            except OSError:
                pass
        return got

    def spaces(self):
        """The mount namespace of the box (bwrap's own process, which also carries the mark, stands outside in ours). Held open until the
        test's end: the kernel gives a freed number to the next box at once, and that may be a parallel test's."""
        got = set()
        for pid in self.left():
            try:
                self.held.append(open(f"/proc/{pid}/ns/mnt", "rb"))
            except OSError:
                continue
            got.add(os.readlink(f"/proc/self/fd/{self.held[-1].fileno()}"))
        got.discard(os.readlink("/proc/self/ns/mnt"))
        assert len(got) == 1, got
        return got

    def up(self):
        return (self.wt / "up").exists() and self.out.exists() and b"session" in self.out.read_bytes()


@pytest.fixture
def suite(world, tmp_path):  # noqa: F811
    s = Suite(world, tmp_path)
    yield s
    for pid in s.left():                    # on code that leaves them
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    for fh in s.held:
        fh.close()


def nobody_in(spaces):
    """No process of this user is in one of these mount namespaces: only the test's own hold (`spaces`) keeps the private /tmp there."""
    for d in filter(str.isdigit, os.listdir("/proc")):
        try:
            if os.readlink(f"/proc/{d}/ns/mnt") in spaces:
                return False
        except OSError:
            pass
    return True


def in_thread(s, script, timeout):
    t = threading.Thread(target=lambda: mergeq_patch.run_suite(s.cmd(script), str(s.wt), s.out, timeout), daemon=True)
    t.start()
    assert until(s.up), s.out.read_text()
    return t


def test_a_normal_end(suite):
    ok, _ = mergeq_patch.run_suite(suite.cmd(SUITE), str(suite.wt), suite.out, 60)
    assert ok and (suite.wt / "up").exists(), suite.out.read_text()
    assert not suite.left()                 # at once: the queue uses the tree again
    assert suite.out.read_text().startswith("session True ")


def test_the_timeout(suite):
    seen = set()
    t = threading.Thread(target=lambda: until(suite.up) and seen.update(suite.spaces()))
    t.start()
    ok, _ = mergeq_patch.run_suite(suite.cmd(LONG), str(suite.wt), suite.out, 6)
    assert not suite.left()
    t.join()
    assert not ok and "suite killed after 6 s" in suite.out.read_text()
    assert len(seen) == 1 and nobody_in(seen)


def test_stop_all(suite):
    t = in_thread(suite, LONG, 120)
    spaces = suite.spaces()
    # the queue writes the record a moment after the suite's start
    assert until(mergeq_patch.suite_record(suite.wt).exists) and mergeq_patch.kill_suite(suite.wt)
    t.join(60)
    assert not t.is_alive() and not suite.left() and nobody_in(spaces)
    assert not mergeq_patch.suite_record(suite.wt).exists()


def test_the_suites_group_is_killed(suite):
    p = box.popen(box.suite(cfg(), str(suite.wt)), shlex.split(suite.cmd(LONG)), str(suite.wt), stdout=suite.out.open("wb"), start_new_session=True)
    assert until(suite.up)
    spaces = suite.spaces()
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    assert box.ended(p) and not suite.left() and nobody_in(spaces)
    assert box.ended(p)                     # asked again: still true


def test_ended_says_no_again(suite):
    """Asked twice about a box that runs: no, both times (a timeout must not make the next answer a yes)."""
    p = box.popen(box.suite(cfg(), str(suite.wt)), shlex.split(suite.cmd(LONG)), str(suite.wt), stdout=suite.out.open("wb"), start_new_session=True)
    try:
        assert until(suite.up)
        assert [box.ended(p, 0.1), box.ended(p, 0.1)] == [False, False] and suite.left()
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    assert box.ended(p) and not suite.left()


def test_the_runner_is_killed(suite):
    code = (f"import sys; sys.path.insert(0, {str(test_ccbridge.ROOT)!r})\nfrom ccbridge import mergeq_patch\n"
            f"mergeq_patch.run_suite({suite.cmd(LONG)!r}, {str(suite.wt)!r}, {str(suite.out)!r}, 600)")
    p = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    try:
        assert until(suite.up)
        spaces = suite.spaces()
    finally:
        p.kill()
        p.wait()
    assert until(lambda: not suite.left()) and until(lambda: nobody_in(spaces))


def test_the_pid_is_this_machines(suite):
    """Inside the suite is a small number; `box.pid` is the one that others here can signal and look up."""
    p = box.popen(box.suite(cfg(), str(suite.wt)), shlex.split(suite.cmd(LONG)), str(suite.wt), stdout=suite.out.open("wb"), start_new_session=True)
    try:
        assert until(suite.up)
        inside = int(suite.out.read_text().split()[2])
        assert box.pid(p) in suite.left() and box.pid(p) not in (inside, p.pid) and jobs.proc_start(box.pid(p))
        with open(f"/proc/{box.pid(p)}/status", encoding="ascii") as fh:
            assert next(x for x in fh if x.startswith("NSpid:")).split()[-1] == str(inside)
        assert not box.ended(p, 0.1)
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def test_the_other_boxes_share_the_machines_pids(world):  # noqa: F811
    p = box.popen(box.checked(cfg(), str(world.wt)), [box.PYTHON, "-c", "import os; print(os.getpid())"], stdout=subprocess.PIPE, text=True)
    assert int(p.communicate(timeout=60)[0]) == box.pid(p) and box.ended(p)
