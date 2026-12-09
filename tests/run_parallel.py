#!/usr/bin/env python3
"""Run the test suite in parallel with the standard library: pytest stays the engine, no xdist.

    python3 tests/run_parallel.py [-j N] [--serial PATTERN ...] [-v] [PATH ...] [-- PYTEST_ARGS ...]

`pytest --collect-only` lists the tests; they are grouped into units (a test class, or a test file's module-level
functions), and a unit whose last measured time is longer than `--split` seconds is split into its single tests.
N workers (default: the CPU count) take units from one queue, longest first by the last run's times
(`--times FILE`, default `<tmp>/ccbridge-run-parallel-times.json`; never inside the repo), else by test count. Each
unit is one `python3 -m pytest` with its own temp dir (TMPDIR / TMP / TEMP), `-p no:cacheprovider` (no shared
`.pytest_cache`) and a JUnit XML report, from which the counts and failures are aggregated. A unit matching
`--serial` (an fnmatch pattern on its id; SERIAL below names the units that must not run beside others: none
today) runs after the parallel phase, alone, and the summary says so.

Exit 0 only when every unit ran and nothing failed: a failed or erroring test, or a unit whose pytest crashed
(no report, or an exit code other than 0 / 1), exits 1; a usage error 2. The summary prints the counts, each
failure, the wall time and the slowest units.
"""
import argparse
import fnmatch
import json
import os
import queue
import shutil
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


def collect(paths, extra, python=sys.executable):
    """The node ids pytest collects from `paths` (with the user's extra args, e.g. `-k`)."""
    p = subprocess.run([python, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *extra, *paths],
                       cwd=ROOT, capture_output=True, text=True)
    ids = [ln.strip() for ln in p.stdout.splitlines() if "::" in ln and not ln.startswith(" ")]
    if p.returncode not in (0, 5):
        raise RuntimeError(f"collection failed (pytest exit {p.returncode}):\n{p.stdout[-3000:]}{p.stderr[-2000:]}")
    return ids


def unit_of(node_id):
    """`file::Class` for a test in a class, else `file` (module-level test functions share one unit)."""
    parts = node_id.split("::")
    return "::".join(parts[:2]) if len(parts) > 2 else parts[0]


def plan(ids, times, split):
    """Units (id, [node ids]) longest first; a unit measured longer than `split` s becomes one unit per test."""
    groups = {}
    for nid in ids:
        groups.setdefault(unit_of(nid), []).append(nid)
    units = []
    for uid, members in groups.items():
        if len(members) > 1 and times.get(uid, 0) > split:
            units += [(nid, [nid]) for nid in members]
        else:
            units.append((uid, members))

    def cost(u):
        uid, members = u
        known = times.get(uid)
        if known is None and len(members) == 1:
            known = times.get(members[0])
        return (known if known is not None else -1, len(members))
    return sorted(units, key=cost, reverse=True)


def load_times(path):
    try:
        data = json.loads(Path(path).read_text())
        return {k: float(v) for k, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError):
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
    tmp = Path(f"{path}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(times, indent=0, sort_keys=True))
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)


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


def run_unit(uid, members, extra, workdir, python=sys.executable, timeout=None):
    """One pytest process on one unit, in a temp dir of its own; returns its result record."""
    tmp = Path(tempfile.mkdtemp(prefix="u", dir=workdir))
    xml = tmp / "junit.xml"
    env = dict(os.environ, TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
    argv = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}", "-o",
            "junit_family=xunit1", *extra, *members]
    t0 = time.monotonic()
    try:
        p = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
        code, out = p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired as e:
        part = [x.decode(errors="replace") if isinstance(x, bytes) else (x or "") for x in (e.stdout, e.stderr)]
        code, out = None, f"unit timed out after {timeout} s\n{part[0]}{part[1]}"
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


def run_all(units, jobs, extra, workdir, python=sys.executable, timeout=None, on_done=None):
    """Run `units` on `jobs` worker threads (each runs one pytest process at a time) from one queue."""
    q, results, lock = queue.Queue(), [], threading.Lock()
    for u in units:
        q.put(u)

    def worker():
        while True:
            try:
                uid, members = q.get_nowait()
            except queue.Empty:
                return
            rec = run_unit(uid, members, extra, workdir, python, timeout)
            with lock:
                results.append(rec)
                if on_done:
                    on_done(rec)
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(jobs, len(units))))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def summarize(results, wall, serial_ids, slowest=10, out=sys.stdout):
    """Print the aggregated counts, failures, crashed units, wall time and slowest units; return the exit code."""
    total = dict.fromkeys(COUNTS, 0)
    for r in results:
        for k in COUNTS:
            total[k] += r["counts"][k]
    crashed = [r for r in results if r["crashed"]]
    for r in results:
        for nid, kind, msg in r["failures"]:
            print(f"\n=== {kind.upper()}: {nid}\n{msg.strip()[-4000:]}", file=out)
    for r in crashed:
        print(f"\n=== CRASHED UNIT ({r['why']}): {r['unit']}\n{r['output'].strip()[-4000:]}", file=out)
    print("\nslowest units:", file=out)
    for r in sorted(results, key=lambda r: r["seconds"], reverse=True)[:slowest]:
        print(f"  {r['seconds']:7.2f}s  {r['unit']}", file=out)
    if serial_ids:
        print(f"ran alone after the parallel phase (--serial / SERIAL): {', '.join(serial_ids)}", file=out)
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
    ap.add_argument("paths", nargs="*", default=None, help="test paths (default: tests, and plugins when it exists)")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2, help="worker processes (default: CPUs)")
    ap.add_argument("--serial", action="append", default=[], help="unit id pattern to run alone at the end")
    ap.add_argument("--split", type=float, default=20.0, help="split a unit longer than this (s) into its tests")
    ap.add_argument("--times", default=str(DEFAULT_TIMES), help="times file (read for ordering, then updated)")
    ap.add_argument("--unit-timeout", type=float, default=900.0, help="kill a unit's pytest after this (s)")
    ap.add_argument("--python", default=sys.executable, help="python running pytest (default: this one)")
    ap.add_argument("--root", default=str(ROOT), help="directory pytest runs in (default: the repo)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print each unit as it ends")
    a = ap.parse_args(argv)
    if a.jobs < 1:
        ap.error("-j must be at least 1")
    ROOT = Path(a.root).resolve()
    paths = a.paths or [d for d in ("tests", "plugins") if (ROOT / d).is_dir()]
    t0 = time.monotonic()
    try:
        ids = collect(paths, extra, a.python)
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    if not ids:
        print("no tests collected", file=sys.stderr)
        return 1
    times = load_times(a.times)
    units = plan(ids, times, a.split)
    patterns = [*SERIAL, *a.serial]
    serial = [u for u in units if any(fnmatch.fnmatch(u[0], p) for p in patterns)]
    parallel = [u for u in units if u not in serial]
    print(f"{len(ids)} tests in {len(units)} units on {a.jobs} workers"
          + (f", {len(serial)} unit(s) alone at the end" if serial else ""), flush=True)

    def done(rec):
        if a.verbose or rec["crashed"] or rec["failures"]:
            mark = "CRASHED" if rec["crashed"] else ("FAILED" if rec["failures"] else "ok")
            print(f"  {mark:7} {rec['seconds']:6.1f}s {rec['unit']}", flush=True)
    workdir = tempfile.mkdtemp(prefix="ccb-par-")
    try:
        results = run_all(parallel, a.jobs, extra, workdir, a.python, a.unit_timeout, done)
        results += run_all(serial, 1, extra, workdir, a.python, a.unit_timeout, done)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    wall = time.monotonic() - t0
    save_times(a.times, times, results)
    return summarize(results, wall, [u[0] for u in serial])


if __name__ == "__main__":
    sys.exit(main())
