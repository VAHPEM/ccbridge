#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Is a test file steady? Runs it again and again on a slow machine and names what turned red.

    python3 tests/steady.py FILE... [--times N] [--mode both|order|side] [--load N] [--limit S] [--seed N]

The tests and a load of busy processes (`--load`, at most 8) share the same 2 CPUs (Linux: `os.sched_setaffinity`), so the
tests become several times slower and the other CPUs stay free. Where a process cannot be pinned, a line says so.
Two modes, each N times (default 5):
  order   all files in ONE pytest session, as the merge queue runs a batch's changed files together: first the order given,
          then its reverse, then orders drawn by `--seed` (printed). Finds what one file leaves behind for the next.
          With two files or more there are at least two rounds.
  side    each file in a pytest process of its own, up to 8 at a time, as `tests/run_suite.sh` does. Finds what files
          share on the machine (a name in /tmp, a port).
Each red test is printed with its count, the rounds it was red in and its first failure; skips are printed with their reason.

Exit 0: tests ran, none was red. 1: something was red. 2: wrong usage. 3: every test was skipped, which proves nothing.
130: stopped. The load ends with this process, however that ends (`kill -9` too)."""
import argparse
import contextlib
import os
import random
import re
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_parallel  # noqa: E402
import tmp_owner  # noqa: E402

CPUS = 2
MOST = 8                # processes of load, and files side by side
SKIP_LINE = re.compile(r"^SKIPPED \[(\d+)\] (.+)$")        # pytest's -rs
BUSY = "import os, sys\nwhile os.getppid() == int(sys.argv[1]):\n    for _ in range(200000):\n        pass\n"


def pin():
    """This process and all it starts, on 2 of its CPUs. -> their numbers, None where that cannot be done."""
    try:
        mine = sorted(os.sched_getaffinity(0))
        some = sorted(random.SystemRandom().sample(mine, min(CPUS, len(mine))))     # two runs at once: seldom the same ones
        os.sched_setaffinity(0, some)
        return some
    except (AttributeError, OSError):
        return None


@contextlib.contextmanager
def load(n):
    """`n` busy processes; each looks whether this process is still its parent, so none outlives it."""
    procs = []

    def end():
        while procs:
            procs[-1].kill()
            procs.pop().wait()
    try:
        for _ in range(n):
            procs.append(subprocess.Popen([sys.executable, "-S", "-c", BUSY, str(os.getpid())], stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        yield end
    finally:
        end()


def orders(files, times, rng):
    """The order of the files in each round: as given, reversed, then drawn."""
    out = [list(files)]
    if len(files) > 1:
        out.append(list(reversed(files)))
    while len(out) < times:
        out.append(rng.sample(files, len(files)))
    return out


class Tally:
    """What was red, what was skipped and how much ran, over all rounds."""

    def __init__(self):
        self.red, self.skips, self.ran = {}, {}, 0

    def add(self, where, rec):
        c = rec["counts"]
        only_skips = rec["code"] == 5 and c["skipped"] and not rec["failures"]     # pytest: "no tests ran"
        self.ran += c["passed"] + c["failed"] + c["errors"]
        for nid, _, text in rec["failures"]:
            self.red.setdefault(nid, []).append((where, text))
        if rec["crashed"] and not only_skips:
            self.red.setdefault(rec["unit"], []).append((where, f"{rec['why']}\n{rec['output']}"))
        for ln in rec["output"].splitlines():
            m = SKIP_LINE.match(ln)
            if m:
                self.skips[m.group(2)] = self.skips.get(m.group(2), 0) + int(m.group(1))
        n = len(rec["failures"]) + (rec["crashed"] and not only_skips)
        print(f"  {where}: {c['passed']} passed, {n} red, {c['skipped']} skipped in {rec['seconds']:.0f} s"
              f" ({rec['unit']})", flush=True)


def one(uid, files, workdir, limit):
    """One pytest session over `files`: run_parallel's record."""
    return run_parallel.run_unit(uid, files, ["-rs"], workdir, timeout=limit, files=True)


def report(tally, n_rounds):
    for what, n in sorted(tally.skips.items()):
        print(f"skipped {n} times: {what[:240]}")
    for nid, seen in sorted(tally.red.items(), key=lambda kv: -len(kv[1])):
        print(f"\n=== RED {len(seen)} times: {nid}\n    in: {', '.join(w for w, _ in seen)}")
        print("\n".join("    " + ln for ln in seen[0][1].strip().splitlines()[-40:]))
    if tally.red:
        print(f"\nNOT STEADY: {len(tally.red)} red in {n_rounds} rounds")
        for nid, seen in sorted(tally.red.items()):
            print(f"  {len(seen)}x {nid}")
        return 1
    if not tally.ran:
        print("\nNOTHING PROVED: every test was skipped, none ran")
        return 3
    print(f"\nsteady: none red in {n_rounds} rounds, {tally.ran} test runs, {sum(tally.skips.values())} skips")
    return 0


def run(a, files, workdir, end_load=lambda: None):
    tally = Tally()
    try:
        return report(tally, rounds(a, files, workdir, end_load, tally))
    except run_parallel.Stopped:
        if tally.red:                       # known before the stop: said
            report(tally, "the finished")
        raise


def rounds(a, files, workdir, end_load, tally):
    """Both modes. -> how many rounds."""
    done = 0
    if a.mode != "side":
        for i, order in enumerate(orders(files, a.times, random.Random(a.seed)), 1):
            done += 1
            if len(files) > 1:
                print(f"  order {i}: {' '.join(order)}", flush=True)
            tally.add(f"order {i}", one("one session", order, workdir, a.limit))
    if a.mode != "order":
        from concurrent.futures import ThreadPoolExecutor
        pool = ThreadPoolExecutor(MOST)
        try:
            for i in range(1, a.times + 1):
                done += 1
                for rec in pool.map(lambda f: one(f, [f], workdir, a.limit), files):
                    tally.add(f"side {i}", rec)
        except run_parallel.Stopped:
            end_load()                      # first: the clean-up runs on the same CPUs
            pool.shutdown(wait=False, cancel_futures=True)
            run_parallel.sweep(workdir)     # else the pool's threads wait for their pytest to end by itself
            raise
        pool.shutdown()
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(prog="steady.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="+", metavar="FILE", help="test files")
    ap.add_argument("--times", type=int, default=5, help="rounds of each mode (default 5)")
    ap.add_argument("--mode", choices=("both", "order", "side"), default="both")
    ap.add_argument("--load", type=int, default=MOST, help=f"busy processes on the tests' CPUs, 0 to {MOST} (default {MOST})")
    ap.add_argument("--limit", type=float, default=1800, help="seconds after which a pytest process is ended, and red (default 1800)")
    ap.add_argument("--seed", type=int, default=1, help="of the drawn orders (default 1)")
    a = ap.parse_args(argv)
    if a.times < 1 or not 0 <= a.load <= MOST or a.limit <= 0:
        ap.error(f"--times from 1, --load from 0 to {MOST}, --limit above 0")
    root, files = str(run_parallel.ROOT), []
    for f in a.files:
        full = os.path.realpath(f)
        if not os.path.isfile(full):
            ap.error(f"no such test file: {f}")
        name = os.path.relpath(full, root) if full.startswith(root + os.sep) else full
        if name not in files:
            files.append(name)
    tmp_owner.sweep()                       # what a killed run left
    stops = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    before = signal.pthread_sigmask(signal.SIG_BLOCK, stops)        # as in run_parallel: no folder stays that nobody knows
    workdir = os.path.realpath(tmp_owner.folder("ccb-steady-"))
    for sig in stops:
        if sig != signal.SIGHUP or signal.getsignal(sig) != signal.SIG_IGN:
            signal.signal(sig, run_parallel.on_signal)
    cpus = pin()
    code = 130
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
        print(f"steady: {len(files)} files, {a.times} times, load {a.load}, seed {a.seed}, "
              + (f"on CPUs {cpus}" if cpus else "NOT PINNED (this system cannot): the load is on all CPUs"), flush=True)
        with load(a.load) as end_load:
            code = run(a, files, workdir, end_load)
    except run_parallel.Stopped as e:
        print(f"\nstopped by {e}", flush=True)
    finally:
        run_parallel.STOP.set()             # a second signal does not cut the clean-up short
        run_parallel.sweep(workdir)         # what a test left behind, or a stopped run's own pytest
        tmp_owner.remove(workdir)
    return code


if __name__ == "__main__":
    t0 = time.monotonic()
    rc = main()
    print(f"exit {rc} after {time.monotonic() - t0:.0f} s", flush=True)
    sys.exit(rc)
