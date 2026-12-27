#!/usr/bin/env python3
"""What config `front_weight` brings (`pane_scope`): how late a thread that sleeps 5 ms wakes up, and how long 100 ms of work takes, in the board's
group and in a pane's program, while a job, a merge test run, a pane's own test suite and a desktop program want every processor. Linux with the
user's systemd, outside the box, about a minute:

    tests/tools/front_weight_bench.py [--weight 1000] [--seconds 6] [--rounds 2]

Everything runs in two slices of its own beside `app.slice` and `ccb.slice`, `ccbbench<pid>a` and `ccbbench<pid>c`, shaped like those two, on 8
processors only. No unit, slice or setting of the user is touched. First a sleeping process of its own goes through the real `pane_scope.put` (into
the slice `ccbbench<pid>c-panes`), and its scope is stopped again: the process has to live on.

Every process ends with this one, however that ends: each holds a pipe from here. The slices are stopped at the end. Exit 0: all was made as it
should be; the numbers are for the reader."""
import argparse
import json
import os
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ccbridge import autostart_linux, config, jobunit, pane_scope  # noqa: E402

CPUS = 8
A, C = f"ccbbench{os.getpid()}a", f"ccbbench{os.getpid()}c"
MANAGER = pane_scope._MANAGER
# argv: how many busy processes. They end when their leader does, and that ends with its stdin
LOAD = """import os, sys, time
leader = os.getpid()
for _ in range(int(sys.argv[1])):
    if os.fork() == 0:
        while os.getppid() == leader:
            end = time.monotonic() + 0.05
            while time.monotonic() < end: pass
        os._exit(0)
print("up", flush=True)
sys.stdin.read()
"""
# argv: seconds. Starts at a line on stdin; half the time sleeps, half the time pieces of 100 ms of processor time, 50 ms apart
PROBE = """import json, sys, time
print("up", flush=True)
if not sys.stdin.readline(): sys.exit()
half, late, work = float(sys.argv[1]) / 2, [], []
end = time.monotonic() + half
while time.monotonic() < end:
    t = time.monotonic(); time.sleep(0.005); late.append((time.monotonic() - t - 0.005) * 1000)
end = time.monotonic() + half
while time.monotonic() < end:
    t, c = time.monotonic(), time.thread_time()
    while time.thread_time() - c < 0.1: pass
    work.append((time.monotonic() - t) * 1000); time.sleep(0.05)
print(json.dumps([late, work]), flush=True)
"""
# what stands in which slice with which weight: (name, slice, weight, busy processes or "probe"). W: the weight under test
BOARD, PANE = "the board's thread", "a pane's program"
JOBS, SUITE, APP = ("jobs", C + "-jobs", 100, 8), ("merge test run", C, 1000, 8), ("desktop program", A, 100, 2)


def ways(w):
    """Way -> ({slice: weight}, the groups). A group holds several members: they share its weight."""
    base = {A: 100, C: 100, C + "-jobs": 100}
    new = dict(base, **{C + "-panes": w})
    return {
        "today": (base, [("board service", A, 100, [BOARD, PANE, 8]), (*JOBS[:3], [8]), (*SUITE[:3], [8]), (*APP[:3], [2])]),
        "new": (new, [("board service", A, w, [BOARD]), ("pane", C + "-panes", 100, [PANE, 8]), (*JOBS[:3], [8]), (*SUITE[:3], [8]), (*APP[:3], [2])]),
        "new, and the pane's suite apart from its program": (new, [
            ("board service", A, w, [BOARD]), ("pane", C + "-panes", 100, [PANE]), ("pane's suite", C + "-panes", 100, [8]),
            (*JOBS[:3], [8]), (*SUITE[:3], [8]), (*APP[:3], [2])])}


class BenchError(Exception):
    pass


def ctl(*args):
    return autostart_linux.systemctl(*args)


def make_slice(name, weight):
    end = time.monotonic() + 5
    while True:             # the one of the last round, just stopped, may still be known
        p = subprocess.run(["busctl", "--user", "--quiet", "--timeout=10", "call", *MANAGER, "StartTransientUnit", "ssa(sv)a(sa(sv))", name + ".slice",
                            "fail", "1", "CPUWeight", "t", str(weight), "0"], env=autostart_linux.session_env(), capture_output=True, text=True)
        if not p.returncode:
            return
        if time.monotonic() > end:
            raise BenchError(f"no slice {name}: {(p.stdout + p.stderr).strip()}")
        time.sleep(0.1)


class Run:
    """The groups of one way, up: their leaders are held by a shell that systemd-run became."""

    def __init__(self):
        self.procs, self.probes, self.lines, self.n = [], {}, [], 0

    def start(self, code, arg):
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", code, str(arg)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             start_new_session=True, preexec_fn=lambda: os.sched_setaffinity(0, self.cpus))
        self.procs.append(p)
        if p.stdout.readline() != "up\n":
            raise BenchError("a process did not start")
        return p

    def up(self, way, seconds):
        self.cpus = sorted(os.sched_getaffinity(0))[-CPUS:]
        slices, groups = way
        for name, w in slices.items():
            make_slice(name, w)
        for name, where, weight, members in groups:
            self.n += 1
            unit, pids = f"{A}-{self.n}-{os.urandom(3).hex()}.scope", []
            for m in members:
                p = self.start(*((LOAD, m) if isinstance(m, int) else (PROBE, seconds)))
                if not isinstance(m, int):
                    self.probes[m] = p
                pids += [p.pid, *kids(p.pid)]
            self.scope(unit, where, weight, pids)
            at = Path(jobunit.CGROUP + jobunit.cgroup(pids[0]))
            self.lines.append(f"  {at.parent.name}/ (weight {read(at.parent)})  {name}: weight {read(at)}, {len(pids)} processes")
        time.sleep(0.5)

    def scope(self, unit, where, weight, pids):
        r = subprocess.run(["busctl", "--user", "--quiet", "--timeout=10", "call", *MANAGER, "StartTransientUnit", "ssa(sv)a(sa(sv))", unit, "fail", "3",
                            "Slice", "s", where + ".slice", "CPUWeight", "t", str(weight), "PIDs", "au", str(len(pids)), *map(str, pids), "0"],
                           env=autostart_linux.session_env(), capture_output=True, text=True)
        end = time.monotonic() + 5
        while any(not jobunit.cgroup(p).endswith("/" + unit) for p in pids):
            if r.returncode or time.monotonic() > end:
                raise BenchError(f"no scope {unit}: {(r.stdout + r.stderr).strip()}")
            time.sleep(0.01)

    def measure(self):
        for p in self.probes.values():
            p.stdin.write("go\n")
            p.stdin.flush()
        return {k: json.loads(p.stdout.readline()) for k, p in self.probes.items()}

    def end(self):
        for p in self.procs:
            try:
                os.killpg(p.pid, signal.SIGKILL)        # not waited for yet, so the number is still its own
            except ProcessLookupError:
                pass
            p.stdin.close()
            p.stdout.close()
            p.wait()
        stop_slices()


def stop_slices():
    ctl("stop", A + ".slice", C + ".slice")


def kids(pid):
    return [int(x) for x in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]


def read(group):
    try:
        return (group / "cpu.weight").read_text().strip()
    except OSError:
        return "?"


def check_put():
    """The real `pane_scope.put` with a process of our own. -> what came of it"""
    old, pane_scope.SLICE = pane_scope.SLICE, C + "-panes.slice"
    load, weighed = config.load, pane_scope.weighed
    pane_scope.weighed = lambda: True           # as after `autostart install`; no unit file is read or written
    config.load = lambda: {"front_weight": 1000}
    p = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        t = time.monotonic()
        why = pane_scope.put(p.pid)
        took, at = (time.monotonic() - t) * 1000, jobunit.cgroup(p.pid)
        if why:
            raise BenchError(f"pane_scope.put: {why}")
        unit = at.rpartition("/")[2]
        said = ctl("show", "-p", "KillMode", "-p", "OOMPolicy", "-p", "ManagedOOMPreference", "-p", "Slice", unit)[1].split()
        rc, out = ctl("stop", unit)
        time.sleep(0.5)
        return f"put: in its scope after {took:.0f} ms; {' '.join(said)}\nscope stopped ({rc} {out}): its process {'lives on' if p.poll() is None else 'ENDED, which is wrong'}"
    finally:
        pane_scope.SLICE, config.load, pane_scope.weighed = old, load, weighed
        p.kill()
        p.wait()


def row(name, what, xs):
    xs = sorted(xs)
    return f"  {name:<20} {what:<16} median {statistics.median(xs):8.2f}  p90 {xs[int(len(xs) * 0.9)]:8.2f}  max {xs[-1]:8.2f} ms  (n {len(xs)})"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--weight", type=int, default=1000)
    ap.add_argument("--seconds", type=float, default=6)
    ap.add_argument("--rounds", type=int, default=2)
    a = ap.parse_args()
    got, trees = {}, {}
    print("load average", *os.getloadavg(), flush=True)
    try:
        print(check_put(), flush=True)
        for _ in range(a.rounds):
            for name, way in ways(a.weight).items():        # in turn: what else the machine does falls on all
                run = Run()
                try:
                    run.up(way, a.seconds)
                    trees[name] = run.lines
                    for who, (late, work) in run.measure().items():
                        had = got.setdefault(name, {}).setdefault(who, ([], []))
                        had[0].extend(late)
                        had[1].extend(work)
                finally:
                    run.end()
    except BenchError as e:
        print(f"front_weight_bench: {e}", file=sys.stderr)
        return 1
    finally:
        stop_slices()
    for name, who in got.items():
        print(f"\n{name}\n" + "\n".join(trees[name]))
        for k, (late, work) in who.items():
            print(row(k, "wakes up late by", late) + "\n" + row(k, "100 ms of work", work))
    print("\nload average", *os.getloadavg())
    return 0


if __name__ == "__main__":
    sys.exit(main())
