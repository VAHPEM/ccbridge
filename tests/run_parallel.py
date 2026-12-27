#!/usr/bin/env python3
"""Run the test suite in parallel with the standard library: pytest stays the engine, no xdist.

    python3 tests/run_parallel.py [-j N] [--files] [--serial PATTERN ...] [-v] [PATH ...] [-- PYTEST_ARGS ...]

`pytest --collect-only` lists the tests; they are grouped into units (a test class, or a test file's module-level
functions), and a unit whose last measured time is longer than `--split` seconds is split into its single tests;
`--files` (`tests/run_suite.sh`): a unit is a whole test file, never split, so a file's tests stay in one process.
N workers (default: the CPU count) take units from one queue, longest first by the last run's times, those without one
(`--times FILE`, default `<tmp>/ccbridge-run-parallel-times.json`; never inside the repo), else by test count. Each
unit is one `python3 -m pytest` with its own temp dir (TMPDIR / TMP / TEMP), `-p no:cacheprovider` (no shared
`.pytest_cache`) and a JUnit XML report, from which the counts and failures are aggregated. A unit matching
`--serial` (an fnmatch pattern on its id; SERIAL below names the units that must not run beside others: none
today) runs after the parallel phase, alone, and the summary says so.

Exit 0 only when every unit ran and nothing failed: a failed or erroring test, or a unit whose pytest crashed
(no report, or an exit code other than 0 / 1), exits 1; a usage error 2. The summary prints the counts, each
failure, the wall time, the slowest units and pytest's own `FAILED <id>` / `ERROR <id>` lines (the merge queue re-runs
those ids; a crashed unit without one gets an `ERROR <unit>` line).

`--pool DIR` (`tests/run_suite.sh`, whose parts run side by side): every run given that folder shares its `-j` slots, so
together they never run more than N units; a serial unit waits for all of them.

Ctrl-C, SIGTERM and SIGHUP (unless ignored at the start: `nohup`) end every process of the run, detached ones included
(`sweep`), then exit 130.
"""
import argparse
import contextlib
import fcntl
import fnmatch
import json
import math
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERIAL = ()          # unit ids (fnmatch) that cannot run beside other tests; every test of the suite is parallel-safe
DEFAULT_TIMES = Path(tempfile.gettempdir()) / "ccbridge-run-parallel-times.json"
COUNTS = ("passed", "failed", "errors", "skipped")
HIDDEN = "[hidden by the box]"   # `box_hides.MARK` in the reason of a skip
HIDDEN_LINE = re.compile(r"^skipped because of the box: (\d+)$")     # `box_hides.summary`, in a box
FAIL_LINE = re.compile(r"^(?:FAILED|ERROR) ([^\s\[]*\[.*?\](?= - |$)|\S+)")  # what `mergeq_patch.FAIL_RE` reads
STOP = threading.Event()        # set by a signal: no unit starts any more


class Stopped(Exception):
    pass


def on_signal(signum, frame):
    if not STOP.is_set():       # a second signal does not interrupt the clean-up
        STOP.set()
        raise Stopped(signal.Signals(signum).name)


def sweep(mark, rounds=50):
    """SIGKILL every process that names the folder `mark` in its command line or environment (each unit's TMPDIR is in
    the run's folder, so whatever its tests started carries it, however far detached), and their descendants (macOS
    shows no environment of a system program). Until none is left: a killed one's parent may have started another."""
    for _ in range(rounds):
        try:
            out = subprocess.run(["ps", "-axEww" if sys.platform == "darwin" else "axeww", "-o",
                                  "pid=,ppid=,stat=,command="], capture_output=True, text=True,
                                 errors="replace").stdout
        except OSError:
            return
        kids, hit = {}, []
        for ln in out.splitlines():
            f = ln.split(None, 3)
            if len(f) == 4 and not f[2].startswith("Z"):
                kids.setdefault(int(f[1]), []).append(int(f[0]))
                if mark in f[3]:
                    hit.append(int(f[0]))
        victims = set()
        while hit:
            pid = hit.pop()
            if pid not in victims and pid > 1 and pid != os.getpid():
                victims.add(pid)
                hit += kids.get(pid, [])
        if not victims:
            return
        for pid in victims:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.1)


def collect(paths, extra, workdir, python=sys.executable):
    """(the node ids pytest collects from `paths` with the user's extra args, e.g. `-k`; how many files skip as a whole because of the box,
    which no unit runs; None: not in a box)."""
    p = subprocess.run([python, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *extra, *paths],
                       cwd=ROOT, capture_output=True, text=True, errors="replace",
                       env=dict(os.environ, TMPDIR=workdir))
    ids = [ln.strip() for ln in p.stdout.splitlines() if "::" in ln and not ln.startswith(" ")]
    if p.returncode not in (0, 5):
        raise RuntimeError(f"collection failed (pytest exit {p.returncode}):\n{p.stdout[-3000:]}{p.stderr[-2000:]}")
    hidden = [int(m.group(1)) for m in map(HIDDEN_LINE.match, p.stdout.splitlines()) if m]
    return ids, sum(hidden) if hidden else None


def unit_of(node_id):
    """`file::Class` for a test in a class, else `file` (module-level test functions share one unit)."""
    parts = node_id.split("::")
    return "::".join(parts[:2]) if len(parts) > 2 else parts[0]


def plan(ids, times, split, files=False):
    """Units (id, [node ids]) longest first, before them those without a known time, most tests first; a unit measured longer than `split` s becomes one unit per test.
    `files`: one unit per test file, never split."""
    groups = {}
    for nid in ids:
        groups.setdefault(nid.split("::")[0] if files else unit_of(nid), []).append(nid)
    units = []
    for uid, members in groups.items():
        if not files and len(members) > 1 and times.get(uid, 0) > split:
            units += [(nid, [nid]) for nid in members]
        else:
            units.append((uid, members))

    def cost(u):
        uid, members = u
        known = times.get(uid)
        if known is None and len(members) == 1:
            known = times.get(members[0])
        return (known if known is not None else float("inf"), len(members))     # unknown: a long one that starts last bounds the run
    return sorted(units, key=cost, reverse=True)


TIMES_LIMIT = 32 << 20      # bytes; the whole suite's times take about 1 MB


def load_times(path):
    """The last run's times, {} without them. The code under test can write their folder, so whatever is found there (a pipe, a file that is no
    list of numbers) costs the order of this run and no more: the run's end puts a good file in its place."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)         # a pipe nobody writes to is opened at once too
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return {}
            text = fh.read(TIMES_LIMIT + 1)
        if len(text) > TIMES_LIMIT:
            return {}
        times = {k: float(v) for k, v in json.loads(text).items()}
        return {k: v for k, v in times.items() if math.isfinite(v)}
    except (OSError, ValueError, AttributeError, TypeError, OverflowError, RecursionError):
        return {}


def save_times(path, times, results):
    """Merge this run's unit and test times into the times file (atomic replace)."""
    split = {}
    for r in results:
        if r["ok_report"]:
            times[r["unit"]] = round(r["seconds"], 2)
            for nid, secs in r["test_times"].items():
                times[nid] = round(secs, 2)
                if r["unit"] == nid and unit_of(nid) != nid:     # a split unit: its group's time = its tests' sum
                    split[unit_of(nid)] = split.get(unit_of(nid), 0) + secs
    for uid, secs in split.items():
        times[uid] = round(secs, 2)
    tmp = None
    try:        # a name of its own: suites with a private /tmp have pid namespaces too, so two may have the same pid
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=os.path.dirname(path) or ".")
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(times, indent=0, sort_keys=True))
        try:
            os.replace(tmp, path)
        except IsADirectoryError:       # no file replaces a folder: it is kept, under a name of its own
            os.rename(path, tmp + ".aside")
            os.replace(tmp, path)
    except OSError:     # a place that cannot be written costs the order of the next run, never this one
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def parse_junit(path):
    """(counts, failures [(node id, kind, message)], per-test seconds) from a pytest JUnit XML file."""
    root = ET.parse(path).getroot()
    counts = dict.fromkeys(COUNTS, 0)
    failures, test_times = [], {}
    for case in root.iter("testcase"):
        cls, name = case.get("classname", ""), case.get("name", "")
        nid = node_id_of(cls, name)
        test_times[nid] = float(case.get("time") or 0)
        bad = [c for c in case if c.tag in ("failure", "error")]
        if bad:
            for c in bad:
                counts["failed" if c.tag == "failure" else "errors"] += 1
                failures.append((nid, c.tag, (c.get("message") or "") + "\n" + (c.text or "")))
        elif any(c.tag == "skipped" for c in case):
            counts["skipped"] += 1
            counts["hidden"] = counts.get("hidden", 0) + any(HIDDEN in (c.get("message") or "") for c in case if c.tag == "skipped")
        else:
            counts["passed"] += 1
    return counts, failures, test_times


def node_id_of(classname, name):
    """JUnit `classname` `tests.test_x.TestY` + `name` back to `tests/test_x.py::TestY::name`."""
    parts = classname.split(".")
    for i in range(len(parts), 0, -1):
        cand = "/".join(parts[:i]) + ".py"
        if (ROOT / cand).is_file():
            return "::".join([cand, *parts[i:], name])
    return f"{classname}::{name}"


def run_unit(uid, members, extra, workdir, python=sys.executable, timeout=None, files=False):
    """One pytest process on one unit, in a temp dir of its own; returns its result record."""
    tmp = Path(tempfile.mkdtemp(prefix="u", dir=workdir))
    xml = tmp / "junit.xml"
    env = dict(os.environ, TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
    whole = "::" not in uid and all(m.startswith(uid + "::") for m in members)
    argv = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}", "-o",
            "junit_family=xunit1", *extra, *(members if not whole or not files else [uid])]
    t0 = time.monotonic()
    try:
        p = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
        code, out = p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired as e:
        part = [x.decode(errors="replace") if isinstance(x, bytes) else (x or "") for x in (e.stdout, e.stderr)]
        code, out = None, f"unit timed out after {timeout} s\n{part[0]}{part[1]}"
        sweep(str(tmp))
    secs = time.monotonic() - t0
    rec = {"unit": uid, "seconds": secs, "code": code, "output": out, "ok_report": False,
           "counts": dict.fromkeys(COUNTS, 0), "failures": [], "test_times": {}}
    try:
        rec["counts"], rec["failures"], rec["test_times"] = parse_junit(xml)
        rec["ok_report"] = True
    except (OSError, ET.ParseError):
        pass
    ran = len(rec["test_times"])            # the distinct tests the report holds
    if not rec["ok_report"]:
        rec["why"] = "no report" if code is not None else "timed out"
    elif code not in (0, 1) or (code == 1 and not rec["failures"]):
        rec["why"] = f"pytest exit {code}"
    elif ran < len(members):
        rec["why"] = f"{len(members) - ran} of its {len(members)} tests missing from the report"
    rec["crashed"] = "why" in rec
    shutil.rmtree(tmp, ignore_errors=True)
    return rec


def no_result(uid, why):
    """The record of a unit that has no result of its own: a crash, so the run is red and names it."""
    return {"unit": uid, "seconds": 0.0, "code": None, "output": "", "ok_report": False, "why": why, "crashed": True,
            "counts": dict.fromkeys(COUNTS, 0), "failures": [], "test_times": {}}


@contextlib.contextmanager
def slot(pool, jobs, every=False):
    """Hold one of the pool's `jobs` slots (`every`: all of them, taken in order, so two such waits cannot block each
    other): a flock on a file of `pool`, gone with this process however it ends. No pool: nothing to hold."""
    held = []
    try:
        if pool and every:
            for n in range(jobs):
                held.append(open(os.path.join(pool, f"slot{n}"), "w"))
                fcntl.flock(held[-1], fcntl.LOCK_EX)
        while pool and not held and not STOP.is_set():
            for n in range(jobs):
                fh = open(os.path.join(pool, f"slot{n}"), "w")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held.append(fh)
                    break
                except OSError:
                    fh.close()
            else:
                time.sleep(0.05)
        yield
    finally:
        for fh in held:
            fh.close()


def run_all(units, jobs, extra, workdir, python=sys.executable, timeout=None, on_done=None, files=False, pool=None,
            slots=0):
    """Run `units` on `jobs` worker threads (each runs one pytest process at a time) from one queue. `pool`: each unit
    holds one of its `slots` (`jobs` < `slots`, the serial units: all of them). Every unit gets a result: one that
    could not be run is a crashed one."""
    q, results, lock = queue.Queue(), [], threading.Lock()
    for u in units:
        q.put(u)

    def worker():
        while not STOP.is_set():
            if q.empty():
                return
            with slot(pool, slots, every=jobs < slots):     # the slot first: the longest unit left is taken then
                try:
                    uid, members = q.get_nowait()
                except queue.Empty:
                    return
                if STOP.is_set():
                    return
                try:
                    rec = run_unit(uid, members, extra, workdir, python, timeout, files)
                except Exception as e:      # no temp dir, no process: this unit is red, the others still run
                    rec = no_result(uid, " ".join(f"{type(e).__name__}: {e}".split()))
            if STOP.is_set():
                return
            with lock:
                results.append(rec)
                if on_done:
                    on_done(rec)
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(jobs, len(units))))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if not STOP.is_set():
        have = {r["unit"] for r in results}
        results += [no_result(uid, "never ran") for uid, _ in units if uid not in have]
    return results


def fail_lines(results):
    """pytest's `FAILED <id> ...` / `ERROR <id> ...` lines of the units (`tests/leftovers.py`'s too), once each; a
    failure or a crash that has none gets one, so the queue always has an id to run again."""
    out = []
    for r in results:
        path, seen = r["unit"].split("::")[0], {}
        for ln in r["output"].splitlines() if r["failures"] or r["crashed"] else ():
            m = FAIL_LINE.match(ln)
            if m and m.group(1).split("::")[0] == path:
                seen.setdefault(m.group(1), ln)
        for nid, kind, _ in r["failures"]:
            if not any(nid.startswith(s) for s in seen):
                seen[nid] = f"{'FAILED' if kind == 'failure' else 'ERROR'} {nid}"
        if r["crashed"] and not seen:
            seen[r["unit"]] = f"ERROR {r['unit']} - {r['why']}"
        out += seen.values()
    return out


def absolute_ids(lines):
    return [re.sub(r"^(FAILED|ERROR) (?=[^\s/]\S*\.py)", lambda m: f"{m.group(1)} {ROOT}/", ln) for ln in lines]


def summarize(results, wall, serial_ids, slowest=10, out=sys.stdout, absolute=False, hidden=None):
    """Print the aggregated counts, failures, crashed units, wall time and slowest units; return the exit code. `hidden`: `collect`'s."""
    total = dict.fromkeys(COUNTS, 0)
    for r in results:
        for k in COUNTS:
            total[k] += r["counts"][k]
    crashed = [r for r in results if r["crashed"]]

    def tail(text):     # indented: it may quote FAILED / ERROR lines, and the queue reads those at a line's start
        return "\n".join("  " + ln for ln in text.strip()[-4000:].splitlines())
    for r in results:
        for nid, kind, msg in r["failures"]:
            print(f"\n=== {kind.upper()}: {nid}\n{tail(msg)}", file=out)
    for r in crashed:
        print(f"\n=== CRASHED UNIT ({r['why']}): {r['unit']}\n{tail(r['output'])}", file=out)
    print("\nslowest units:", file=out)
    for r in sorted(results, key=lambda r: r["seconds"], reverse=True)[:slowest]:
        print(f"  {r['seconds']:7.2f}s  {r['unit']}", file=out)
    if serial_ids:
        print(f"ran alone after the parallel phase (--serial / SERIAL): {', '.join(serial_ids)}", file=out)
    lines = fail_lines(results)
    if absolute:
        lines = absolute_ids(lines)
    if lines:
        print("\n" + "\n".join(lines), file=out)
    n = (hidden or 0) + sum(r["counts"].get("hidden", 0) for r in results)
    if n or hidden is not None:                 # in a box 0 is said too; read by `ccbridge/mergeq_outside.py`
        print(f"\nskipped because of the box: {n}", file=out)
    parts = [f"{total[k]} {k}" for k in COUNTS if total[k] or k == "passed"]
    if crashed:
        parts.append(f"{len(crashed)} crashed unit(s)")
    print(f"\n{', '.join(parts)} in {wall:.1f}s wall ({len(results)} units)", file=out)
    return 1 if (total["failed"] or total["errors"] or crashed) else 0


def main(argv=None):
    global ROOT
    argv = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(prog="run_parallel.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="*", default=None, help="test paths (default: core tests; the plugin checkouts: tests/run_suite.sh)")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2, help="worker processes (default: CPUs)")
    ap.add_argument("--files", action="store_true", help="one unit per test file (default: per test class)")
    ap.add_argument("--absolute", action="store_true", help="FAILED / ERROR lines name <root>/<id> (a plugin checkout)")
    ap.add_argument("--serial", action="append", default=[], help="unit id pattern to run alone at the end")
    ap.add_argument("--split", type=float, default=20.0, help="split a unit longer than this (s) into its tests")
    ap.add_argument("--times", default=str(DEFAULT_TIMES), help="times file (read for ordering, then updated)")
    ap.add_argument("--unit-timeout", type=float, default=900.0, help="kill a unit's pytest after this (s)")
    ap.add_argument("--python", default=sys.executable, help="python running pytest (default: this one)")
    ap.add_argument("--root", default=str(ROOT), help="directory pytest runs in (default: the repo)")
    ap.add_argument("--pool", help="folder whose -j slots this run shares with the other runs given it")
    ap.add_argument("-v", "--verbose", action="store_true", help="print each unit as it ends")
    a = ap.parse_args(argv)
    if a.jobs < 1:
        ap.error("-j must be at least 1")
    ROOT = Path(a.root).resolve()
    paths = a.paths or ["tests"]
    stops = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    before = signal.pthread_sigmask(signal.SIG_BLOCK, stops)        # one that comes meanwhile waits: no folder stays that nobody knows
    workdir = os.path.realpath(tempfile.mkdtemp(prefix="ccb-par-"))
    for sig in stops:
        # `nohup`: a hang-up stays ignored. Not so SIGINT, which bash ignores for its `&` parts (run_suite.sh)
        if sig != signal.SIGHUP or signal.getsignal(sig) != signal.SIG_IGN:
            signal.signal(sig, on_signal)
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
        return run(a, paths, extra, workdir)
    except Stopped as e:
        for _ in range(2):                  # twice: a unit that was just being started
            sweep(workdir)
            time.sleep(0.2)
        print(f"\nstopped by {e}: every process of the run was ended", flush=True)
        return 130
    finally:
        STOP.set()                          # the run is over: a stop from here on does not cut the clean-up short
        shutil.rmtree(workdir, ignore_errors=True)


def run(a, paths, extra, workdir):
    """Collect, run every unit in `workdir`, print the summary. -> exit code."""
    t0 = time.monotonic()
    try:
        ids, hidden = collect(paths, extra, workdir, a.python)
    except RuntimeError as e:
        lines = str(e).splitlines()
        print("\n".join(absolute_ids(lines) if a.absolute else lines), file=sys.stderr)
        return 1
    if not ids:
        print("no tests collected", file=sys.stderr)
        return 1
    times = load_times(a.times)
    units = plan(ids, times, a.split, a.files)
    patterns = [*SERIAL, *a.serial]
    serial = [u for u in units if any(fnmatch.fnmatch(u[0], p) for p in patterns)]
    parallel = [u for u in units if u not in serial]
    print(f"{len(ids)} tests in {len(units)} units on {a.jobs} workers"
          + (f", {len(serial)} unit(s) alone at the end" if serial else ""), flush=True)

    def done(rec):
        if a.verbose or rec["crashed"] or rec["failures"]:
            mark = "CRASHED" if rec["crashed"] else ("FAILED" if rec["failures"] else "ok")
            print(f"  {mark:7} {rec['seconds']:6.1f}s {rec['unit']}", flush=True)
    results = run_all(parallel, a.jobs, extra, workdir, a.python, a.unit_timeout, done, a.files, a.pool, a.jobs)
    results += run_all(serial, 1, extra, workdir, a.python, a.unit_timeout, done, a.files, a.pool, a.jobs)
    wall = time.monotonic() - t0
    save_times(a.times, times, results)
    return summarize(results, wall, [u[0] for u in serial], absolute=a.absolute, hidden=hidden)


if __name__ == "__main__":
    sys.exit(main())
