#!/usr/bin/env python3
"""What config `suite_weight` brings: the same test files, as the merge queue runs them, without load, with load as today, and with load and the
weight. Linux, with the user's systemd; the orchestrator runs it, from main, while queue, jobs and panes are quiet:

    tests/tools/suite_weight_bench.py [--weight 1000] [--times 3]

Two loads, each by itself: 64 busy processes in the jobs' slice, and 32 in the control group of the board's service, where the panes' checks run.
"As today" is a start in the board's group; the run with the weight begins there too and gets its scope from `suite_scope`. The load average
stands beside each run. A clone of this checkout and a ccbridge home of its own in one folder, removed at the end; no setting is changed, nothing
of the queue is touched.

The load ends however this ends: its leader lives by a pipe from here, which a SIGKILL closes too, and each busy process by its leader. So does
the test run. Exit 0: every run was made as it should be; a red test is only counted, since the times are what is asked."""
import argparse
import fcntl
import json
import os
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ccbridge import autostart_linux, box, config, jobunit, mergeq_patch, suite_scope  # noqa: E402

# half a minute each when the machine is quiet: git, small programs and Python; no Docker, no units, no measured times
FILES = tuple(f"tests/test_{x}.py" for x in (
    "token_levers", "review_need", "handoff_mine", "review_delta_main", "plan_link", "review_base", "names_cli", "merge_queue", "merge_rule_queue",
    "start_lock", "eureka_flows", "eureka_cli", "api_billing", "finish_board", "finish_safety", "mergeq_short_culprit"))
NONE, JOBS, BOARD = "no load", "jobs' slice", "board's group"
LOADS = {JOBS: 64, BOARD: 32}
WAYS = ("without load", "load, as today", "load and weight")
SETTLE_S = 3.0
WAIT_S = 30.0
# argv: how many, a control group's folder to go into first or "". One busy process looks for its leader twenty times a second
LOAD = """import os, sys, time
if sys.argv[2]:
    with open(sys.argv[2] + "/cgroup.procs", "w") as fh:
        fh.write(str(os.getpid()))
leader = os.getpid()
for _ in range(int(sys.argv[1])):
    if os.fork() == 0:
        while os.getppid() == leader:
            end = time.monotonic() + 0.05
            while time.monotonic() < end:
                pass
        os._exit(0)
print("up", flush=True)
sys.stdin.read()
"""


class BenchError(Exception):
    pass


def board_group():
    """The control group of the board's service, a path below `jobunit.CGROUP`."""
    rc, out = autostart_linux.systemctl("show", "-p", "ControlGroup", "--value", autostart_linux.UNIT)
    path = out.strip()
    if rc or not path.startswith("/") or not os.path.isdir(jobunit.CGROUP + path):
        raise BenchError(f"{autostart_linux.UNIT} has no control group here ({out or rc}): is the board's service on?")
    return path


def _systemd_run(slice_, *argv):
    return [os.environ.get("CCBRIDGE_SYSTEMD_RUN") or "systemd-run", "--user", "--scope", "--quiet", "--collect", "--no-ask-password",
            f"--unit=ccb-bench-{os.getpid()}-{os.urandom(4).hex()}.scope", f"--slice={slice_}", "--", *argv]


class Load:
    """`with Load(where, n, board):` n busy processes, all in the group `where` names."""

    def __init__(self, where, n, board):
        self.where, self.n, self.board, self.p = where, n, board, None

    def __enter__(self):
        me = [sys.executable, "-I", "-S", "-c", LOAD, str(self.n)]
        argv = _systemd_run("ccb-jobs.slice", *me, "") if self.where == JOBS else me + [jobunit.CGROUP + self.board]
        try:
            self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=autostart_linux.session_env(),
                                      start_new_session=True)
            if self.p.stdout.readline() != b"up\n":
                raise BenchError(f"the load for the {self.where} did not start")
            at = jobunit.cgroup(self.p.pid)
            if not (at == self.board if self.where == BOARD else "ccb-jobs.slice" in at.split("/")):
                raise BenchError(f"the load for the {self.where} is in {at or 'no group'}")
            time.sleep(SETTLE_S)
        except BaseException:
            self.end()
            raise
        return self

    def __exit__(self, *exc):
        self.end()

    def end(self):
        p, self.p = self.p, None
        if p:
            try:
                os.killpg(p.pid, signal.SIGKILL)        # not waited for yet, so the number is still its own
            except ProcessLookupError:
                pass
            p.stdin.close()
            p.stdout.read()         # to its end: each busy process holds it too, and the next run must not begin beside one
            p.stdout.close()
            p.wait()


def one(top, weight, limit):
    """In a process of its own (`one` as the first word): a run of FILES by the queue's own function. Prints what came of it."""
    threading.Thread(target=_until_the_bench_ends, args=(top / "wt",), daemon=True).start()
    jobs = max(1, min(16, (os.cpu_count() or 2) // 2))          # as tests/run_suite.sh
    cmd = shlex.join(["python3", "tests/run_parallel.py", "--files", "-j", str(jobs), *FILES])
    out, began = top / "run.out", time.monotonic()
    ok, ids = mergeq_patch.run_suite(cmd, str(top / "wt"), out, limit)
    took, text = time.monotonic() - began, out.read_text(encoding="utf-8", errors="replace")
    print(json.dumps({"seconds": round(took, 1), "ok": ok, "red": len(ids), "ran": " passed" in text,
                      "no_scope": next((x for x in text.splitlines() if x.startswith("merge queue: suite_weight")), "")}), flush=True)


def _until_the_bench_ends(wt):
    while os.read(0, 4096):         # not `sys.stdin`: Python aborts at its own end when a thread still holds that one's lock
        pass
    mergeq_patch.kill_suite(wt)
    suite_scope.end_left(wt)
    os._exit(1)


class Bench:
    def __init__(self, top, weight, times, limit):
        self.top, self.weight, self.times, self.limit = top, weight, times, limit
        self.board, self.rows = board_group(), []

    def prepare(self):
        subprocess.run(["git", "clone", "-q", str(ROOT), str(self.top / "wt")], check=True)

    def run(self, weight):
        """One run that begins in the board's group -> what `one` printed"""
        wt, home = self.top / "wt", self.top / "home"
        for what in (["reset", "--hard", "-q"], ["clean", "-ffdqx"]):
            subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *what], cwd=str(wt), check=True)
        home.mkdir(exist_ok=True, mode=0o700)
        (home / "config.json").write_text(json.dumps({"box": "on" if box.on() else "off", "suite_weight": weight}))
        # a shell first goes into the group, then becomes the run: all it starts is there from the beginning
        p = subprocess.Popen(["/bin/sh", "-c", 'echo $$ > "$0/cgroup.procs" && exec "$@"', jobunit.CGROUP + self.board, sys.executable,
                              os.path.abspath(__file__), "one", str(self.top), str(weight), str(self.limit)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, env=dict(autostart_linux.session_env(), CCBRIDGE_HOME=str(home)), start_new_session=True)
        try:
            if not _until(lambda: jobunit.cgroup(p.pid) == self.board or p.poll() is not None) or p.poll() is not None:
                raise BenchError(f"the run did not get into the board's group: it is in {jobunit.cgroup(p.pid) or 'none'}")
            said = p.stdout.readline()
        finally:
            p.stdin.close()                 # it ends its suite, then itself
            try:
                p.wait(WAIT_S)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            p.stdout.close()
        try:
            got = json.loads(said)
        except ValueError:
            raise BenchError(f"the run ended without a word; its output: {self.top / 'run.out'}") from None
        if p.returncode < 0:
            raise BenchError(f"the run's process was ended by signal {-p.returncode}")
        if weight and got["no_scope"]:
            raise BenchError(got["no_scope"])
        if not got["ran"]:
            raise BenchError("no test ran: " + (self.top / "run.out").read_text(errors="replace")[-600:])
        return got

    def measure(self, where, way):
        weight, before = self.weight if way == WAYS[2] else 0, os.getloadavg()[0]
        if where == NONE:
            got = self.run(weight)
        else:
            with Load(where, LOADS[where], self.board):
                got = self.run(weight)
        self.rows.append(dict(got, where=where, way=way, before=before, after=os.getloadavg()[0]))
        print(line(self.rows[-1]), flush=True)

    def all(self):
        for _ in range(self.times):         # in turns: a machine that gets busier meanwhile touches all of them
            self.measure(NONE, WAYS[0])
            for where in LOADS:
                for way in WAYS[1:]:
                    self.measure(where, way)


def _until(what):
    end = time.monotonic() + WAIT_S
    while not (got := what()) and time.monotonic() < end:
        time.sleep(0.02)
    return got


def line(r):
    return (f"{r['where']:14} {r['way']:16} {r['seconds']:8.1f} s   load average {r['before']:5.1f} -> {r['after']:5.1f}"
            + (f"   {r['red']} red" if r["red"] else ""))


def table(rows, weight):
    """For each load the three ways: every time, the median, how many times the quiet run, and how much of the added time the weight takes away."""
    out = []
    for where, n in LOADS.items():
        out.append(f"\n{n} busy processes in the {where} (weight {weight})")
        mid = {}
        for way in WAYS:
            got = [r for r in rows if r["way"] == way and r["where"] in (NONE, where)]
            mid[way] = statistics.median(r["seconds"] for r in got)
            out.append(f"  {way:16} median {mid[way]:7.1f} s  {mid[way] / mid[WAYS[0]]:5.2f} x   runs "
                       + ", ".join(f"{r['seconds']:.1f} (load {r['before']:.0f}-{r['after']:.0f})" for r in got))
        added = mid[WAYS[1]] - mid[WAYS[0]]
        out.append("  the load added no time: nothing to win here" if added <= 0 else
                   f"  of the {added:.1f} s the load adds, the weight takes away {100 * (mid[WAYS[1]] - mid[WAYS[2]]) / added:.0f} %")
    return "\n".join(out)


def main(argv=None):
    if (argv or sys.argv[1:])[:1] == ["one"]:
        top, weight, limit = (argv or sys.argv[1:])[1:]
        if config.load()["suite_weight"] != int(weight):
            raise SystemExit("this run's own config does not say its weight")
        return one(Path(top), int(weight), float(limit))
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--weight", type=int, default=1000)
    ap.add_argument("--times", type=int, default=3)
    ap.add_argument("--limit", type=float, default=1800, help="seconds for one run")
    a = ap.parse_args(argv)
    if not 1 <= a.weight <= suite_scope.MOST or a.times < 1:
        ap.error(f"--weight is 1 to {suite_scope.MOST}, --times at least 1")
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, lambda n, _: sys.exit(128 + n))
    top = config.home() / "scratch" / "suite-weight-bench"
    top.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{top}.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("a bench runs already", file=sys.stderr)
            return 1
        shutil.rmtree(top, ignore_errors=True)          # of one that was killed
        top.mkdir(mode=0o700)
        try:
            b = Bench(top, a.weight, a.times, a.limit)
            b.prepare()
            b.all()
            print(table(b.rows, a.weight))
        except BenchError as e:
            print(f"suite_weight_bench: {e}", file=sys.stderr)
            return 1
        finally:
            shutil.rmtree(top, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
