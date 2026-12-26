# -*- coding: utf-8 -*-
"""Job directories, metadata, process liveness and stopping.

One job = one detached runner process = one `claude -p` invocation (kind "claude") or one
`beacon watch` (kind "beacon"). Layout of ~/.ccbridge/jobs/<id>/:

    meta.json       what was asked: kind, cwd, title, session, mode, command (CLI at creation, then runner)
    meta.lock       the flock every read-modify-write of meta.json holds (`Job.update`)
    brief.md        the prompt sent to Claude Code (kind claude) / checklist.md (kind beacon)
    runner.pid      pid of the runner (written once at the start, read by everyone); runner.lock: held while it lives
    child.pid       pid of claude / beacon watch (written once by the runner)
    stream.jsonl    Claude Code's stream-json output, line by line (kind claude)
    watch.out       beacon watch's stdout (kind beacon)
    stderr.log      the child's stderr
    runner.log      the runner's own log
    result.json     the outcome, written by the runner when the child exits
    stop.requested  created by `ccbridge stop`
    view.command    the Terminal window's script (closes its window when the job ends)
    window.log      what happened to the window (closed, or why not)

`ccbridge cleanup` keeps its helper window's script and report in ~/.ccbridge/cleanup/ while it runs.
"""
import contextlib
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config, proctree, stopall, watch_round

ACTIVE = ("starting", "running")


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def slug(text, n=32):
    s = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()
    return s[:n].strip("-") or "job"


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    with open(tmp, "w", encoding="utf-8", errors="backslashreplace") as fh:     # a lone surrogate: its JSON escape
        json.dump(obj, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(path):
    """An exclusive flock on `path` (created) for a read-modify-write of the file beside it; the kernel drops it
    when the descriptor closes, on every path and when the process dies. Innermost lock: nothing else is taken
    while it is held (`Job.update`, `Task.update`)."""
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with watch_round.fresh():
            yield
    finally:
        os.close(fd)


def read_json(path, default=None):
    try:
        return watch_round.load(path)        # inside a round: opened again only when it changed
    except (FileNotFoundError, ValueError):
        return default


def read_pid(path):
    try:
        return int(Path(path).read_text().strip() or 0) or None
    except (FileNotFoundError, ValueError):
        return None


# --- one `ps` per command: `with ps_snapshot():` (board, tick) answers pid_alive / proc_start / _runner_in_ps from
# one table. Only a process that `proctree.probe` finds alive is looked up; a pid missing from the table (started
# after it) or whose row does not match `expect` (reused since) gets its own fresh `ps` once, which replaces the row.
_SNAP = watch_round.Snap()               # this thread's
UNREADABLE_TRIES = 3                     # `ps -p` tries for a row whose arguments ps cannot read yet


@contextlib.contextmanager
def ps_snapshot():
    """Within it, at most one `ps -A` (taken at the first need) serves every liveness check; nested: the outer one."""
    _SNAP["depth"] += 1
    try:
        yield
    finally:
        _SNAP["depth"] -= 1
        if not _SNAP["depth"]:
            _SNAP.update(table=None, fresh={})


def _ps_rows(args):
    """{pid: (stat, lstart, command)} from `ps <args> -ww -o pid=,stat=,lstart=,command=`, or None when ps fails."""
    try:
        r, fix = proctree.steady(lambda: subprocess.run(["/bin/ps", *args, "-ww", "-o", "pid=,stat=,lstart=,command="],
            capture_output=True, text=True, errors="replace", timeout=5, env=dict(proctree.PS_ENV)))
    except (OSError, subprocess.SubprocessError):
        return None
    rows = {}
    for ln in r.stdout.splitlines():
        f = ln.split(None, 7)            # pid, stat, lstart (5 words: "Sat Nov 21 21:03:06 2026"), command
        if len(f) >= 7 and f[0].isdigit():
            rows[int(f[0])] = (f[1], fix(f[2:7]), f[7] if len(f) > 7 else "")
    return rows


def _table():
    if not _SNAP["depth"]:
        return None
    if _SNAP["table"] is None:
        _SNAP["taken"], _SNAP["table"] = time.time(), _ps_rows(["-A"]) or {}
    return _SNAP["table"]


def snapshot_row(pid):      # `watch_round.host_info`
    """(when looked at, (start, command)) of `pid` in the snapshot; (0.0, None): no snapshot, or not in it."""
    row = (_table() or {}).get(pid)
    return (_SNAP["fresh"].get(pid, _SNAP["taken"]), (row[1], row[2].rstrip())) if row else (0.0, None)


def _unreadable(row):
    """macOS `ps` shows `(name)` when it cannot read a process's arguments (right after its exec, while it exits):
    such a row cannot say whose process it is."""
    return row[2].strip().startswith("(") and row[2].strip().endswith(")")


def _row(pid, expect=None, fresh=False):
    """(stat, lstart, command) of `pid`: from the snapshot when it has a matching row (not with `fresh`), else from
    its own `ps`; None when there is no such process, False when ps cannot say (ps failed, or with `expect` the
    arguments stayed unreadable over a few tries: never memoised, the next check asks again). Only a row whose
    arguments were read is stored back into the snapshot (a mismatching one = pid reused, definitive)."""
    table = None if fresh else _table()
    if table is not None and pid in table and (expect is None or expect in table[pid][2] or pid in _SNAP["fresh"]) \
            and watch_round.same(pid, table[pid][1], _SNAP["fresh"].get(pid, _SNAP["taken"])) is not False:
        return table[pid]                # still that process: not ended, not a zombie, its pid not reused
    at = time.time()
    for attempt in range(UNREADABLE_TRIES):
        rows = _ps_rows(["-p", str(pid)])
        if rows is None:
            return False
        row = rows.get(pid)
        if row is None or expect is None or not _unreadable(row):
            break
        if attempt + 1 == UNREADABLE_TRIES:
            return False
        time.sleep(0.05)
    if table is not None and row is not None and not _unreadable(row):
        table[pid] = row
        _SNAP["fresh"][pid] = at
    return row


def pid_alive(pid, expect=None, fresh=False):
    """True if `pid` is a live (non-zombie) process. With `expect`, its command line must also contain that text, so a
    pid the system reused for something else does not count. `fresh`: never from a snapshot (`stop` waits for an end)."""
    if not pid:
        return False
    try:
        proctree.probe(pid)
    except ProcessLookupError:
        return False
    except PermissionError:              # another user's process: never one of our jobs' (they run as us)
        return expect is None
    row = _row(pid, expect, fresh)
    if row is False:                     # ps failed or cannot read its arguments: it exists, by `probe`
        return True
    if not row or row[0].startswith("Z"):
        return False
    return expect is None or expect in row[2]


def descendants(pid):
    """All descendant pids of `pid` (children first), from one `ps` snapshot."""
    try:
        out = subprocess.run(["/bin/ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True,
                             timeout=5, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"}).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids, found, todo = {}, [], [pid]
    for p, parent in (f for f in map(str.split, out.splitlines()) if len(f) == 2):
        kids.setdefault(int(parent), []).append(int(p))
    while todo:
        new = [p for p in kids.get(todo.pop(0), ()) if p != pid and p not in found]
        found += new
        todo += new
    return found


class Job:
    def __init__(self, path):
        self.dir = Path(path)
        self.id = self.dir.name

    def p(self, name):
        return self.dir / name

    @property
    def meta(self):
        return read_json(self.p("meta.json"), {}) or {}

    def update(self, **fields):
        with locked(self.p("meta.lock")):      # two writers (runner, `stop` / fail_job) never drop a field
            m = self.meta
            m.update(fields)
            write_json(self.p("meta.json"), m)
        return m

    @property
    def result(self):
        return read_json(self.p("result.json"))

    @property
    def runner_pid(self):
        return read_pid(self.p("runner.pid"))

    @property
    def child_pid(self):
        return read_pid(self.p("child.pid"))

    def status(self, m=None):
        """Recorded status, corrected when the runner died without recording its end. `m`: its meta, already read. A
        runner found gone sends the meta to be read once more: one that recorded its end and exited after `m` was
        read ended as recorded, never `lost`."""
        m = self.meta if m is None else m
        st = m.get("status", "unknown")
        runner = self.runner_pid or m.get("runner_pid")
        if st in ACTIVE and not pid_alive(runner, expect=self.id):
            again = self.meta                   # the runner may have recorded its end and exited since `m` was read
            if again.get("status", st) not in ACTIVE:
                return again["status"]
            if st == "starting" and (time.time() - float(m.get("created_ts") or 0) < 20
                                     or (not runner and starter_alive(m))):
                return "starting"       # no runner yet and its starter is still at work (beacon's first steps)
            return "lost"
        return st

    def elapsed(self):
        m = self.meta
        start = float(m.get("started_ts") or m.get("created_ts") or time.time())
        end = float(m.get("ended_ts") or time.time())
        return max(0.0, end - start)


def new_job(title, kind, **meta):
    stopall.refuse(bare=not meta.get("task"))     # Stop all: no job of any kind; a pause: no bare job (a task queues)
    root = config.jobs_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = time.strftime("%Y%m%d-%H%M%S") + "-" + slug(title)
    for i in range(100):
        d = root / (base if i == 0 else f"{base}-{i}")
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            continue
        job = Job(d)
        write_json(job.p("meta.json"), dict(meta, id=job.id, kind=kind, title=title, status="starting",
                                            created=now_iso(), created_ts=time.time()))
        return job
    raise RuntimeError("could not allocate a job directory")


# spawn_runner's first process: starts the runner in a session of its own, writes its pid (argv 1) and ends
_DETACH = ("import subprocess, sys; p = subprocess.Popen(sys.argv[2:], start_new_session=True); "
           "open(sys.argv[1], 'w').write(f'{p.pid}\\n'); p.returncode = 0")


def spawn_runner(job):
    """Start the detached runner for `job` (new session, no inherited pipes, double fork: launchd's child); records
    runner.pid. A pane's stop kills what descends from its host or carries its tag: a job started from a pane outlives
    it, so the runner gets a tag of its own (no killer knows it; `refuse_inside_worker` still refuses) for the host's."""
    from . import jobunit, ledgerio, ptyhost, termlaunch   # here: the board server must start without them
    drop = termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS   # a worker can ps -E its parent
    env = {k: v for k, v in termlaunch.no_screen(os.environ).items() if k not in drop}
    tags, host = env.get(proctree.TAG_VAR, "").split(","), os.environ.get(ptyhost.HOST_TAG_VAR)
    if host and host in tags:
        env[proctree.TAG_VAR] = ",".join([t for t in tags if t != host] + [proctree.new_tag()])
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
    argv = [sys.executable, "-m", "ccbridge", "_runner", str(job.dir)]
    if jobunit.start(job, argv, env):       # config job_units: a control group of its own
        return job.runner_pid
    with open(job.p("runner.log"), "ab") as log:
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", _DETACH, str(job.p("runner.pid")), *argv], cwd=str(job.dir),
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, start_new_session=True)
    if cut := proctree.wait_through(p):     # an interrupt waits until the runner's pid is known: it runs all the same
        raise cut
    if p.returncode or not job.runner_pid:
        raise OSError(f"the runner did not start (exit {p.returncode}): see {job.p('runner.log')}")
    return job.runner_pid


def proc_start(pid):
    """When process `pid` started, as `ps` reports it (lstart, blanks normalised; to tell a process from a later one
    that reuses its pid), or None when there is no such process or `ps` cannot say."""
    if not pid:
        return None
    row = _row(pid)
    return row[1] if row else None


def _runner_in_ps(job):
    """A runner process for `job` in `ps` (the runner's command line ends with the job's dir): in the snapshot, else
    in a fresh `ps` (a runner spawned after the snapshot is never missed). Rare: a starter that died."""
    tail = f"_runner {job.dir}"
    for table in (_table(), _ps_rows(["-A"])):
        if table and any(not st.startswith("Z") and cmd.rstrip().endswith(tail) for st, _, cmd in table.values()):
            return True
    return False


def starter_alive(m):
    """The ccbridge process that created the job (meta `starter_pid`) still lives: same pid, same start time."""
    starter = m.get("starter_pid")
    if not starter or not pid_alive(starter):
        return False
    want, now = m.get("starter_start"), proc_start(starter)
    return not want or not now or " ".join(want.split()) == " ".join(now.split())


def holds_now(job):
    """The resources `job` holds right now: its recorded `holds` while it is live, else []. Live = recorded as
    starting / running AND its runner is alive (runner.pid, or the pid the runner wrote into meta, checked with
    the job id on its command line); before a runner exists, the ccbridge process that is starting it is alive
    (same pid, same start time). Nothing is stored apart from the job, so a job that ended however it ended
    (done, failed, stopped, needs_human, runner killed, reboot) holds nothing."""
    m = job.meta
    holds = list(m.get("holds") or [])
    if not holds or m.get("status") not in ACTIVE:
        return []
    pid = job.runner_pid or m.get("runner_pid")
    if pid:
        return holds if pid_alive(pid, expect=job.id) else []
    if starter_alive(m):
        return holds
    # the starter is gone: a runner it spawned just before dying, before runner.pid / meta named it
    return holds if _runner_in_ps(job) else []


def all_jobs():
    root = config.jobs_dir()
    if not root.is_dir():
        return []
    return sorted((Job(d) for d in root.iterdir() if d.is_dir() and (d / "meta.json").exists()),
                  key=lambda j: j.id)


def active_jobs():
    """Jobs recorded as starting / running whose runner (or starter) still lives; an ended job costs one meta read."""
    out = []
    for j in all_jobs():
        m = j.meta
        if m.get("status") in ACTIVE and j.status(m) in ACTIVE:
            out.append(j)
    return out


def active_job_in(cwd, exclude=None):
    """The running job whose working directory is `cwd` (one job per working tree), or None."""
    want = os.path.realpath(cwd)
    for j in active_jobs():
        if j.id != exclude and os.path.realpath(j.meta.get("cwd") or "") == want:
            return j
    return None


def resolve(ref=None):
    """A job by id, unique id prefix, unique substring, or the newest one (ref None / 'last')."""
    jobs = all_jobs()
    if not jobs:
        raise LookupError("no jobs yet")
    if not ref or ref in ("last", "latest"):
        return jobs[-1]
    for j in jobs:
        if j.id == ref:
            return j
    for test in (lambda j: j.id.startswith(ref), lambda j: ref in j.id):
        hits = [j for j in jobs if test(j)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise LookupError(f"{ref!r} matches {len(hits)} jobs: " + ", ".join(j.id for j in hits[-5:]))
    raise LookupError(f"no job matches {ref!r}")


def _wait_gone(pid, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if not pid_alive(pid, fresh=True):
            return True
        time.sleep(0.25)
    return not pid_alive(pid, fresh=True)


def _signal_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def stop(job, grace_int=20.0, grace_term=10.0):
    """Stop a job: SIGINT to the child (Claude Code ends its turn; beacon watch ends cleanly and writes its report), then
    SIGTERM to its group, SIGKILL to it and every descendant, then the job's unit if any. Returns a list of what was done."""
    from . import jobkill, jobunit
    job.p("stop.requested").write_text(now_iso() + "\n")
    done = []
    child = job.child_pid
    alive = bool(child) and pid_alive(child, fresh=True)
    seen = jobkill.snapshot_tree(child, job.meta.get("kill_tag")) if alive else {}   # G1: before any signal
    if child and pid_alive(child, fresh=True) and _kill(child, signal.SIGINT):
        done.append(f"SIGINT -> {child}")
        if not _wait_gone(child, grace_int):
            kids = descendants(child)
            _signal_group(child, signal.SIGTERM)
            done.append(f"SIGTERM -> group {child}")
            if not _wait_gone(child, grace_term):
                for p in [child] + kids + descendants(child):
                    try:
                        os.kill(p, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                done.append(f"SIGKILL -> {child} and {len(kids)} descendant(s)")
    runner = job.runner_pid
    if runner and pid_alive(runner, fresh=True) and not _wait_gone(runner, 10) and _kill(runner, signal.SIGTERM):
        done.append(f"SIGTERM -> runner {runner}")
    # G1: what the job started and left behind (background shells re-parented to pid 1, their groups)
    done += [x for x in jobkill.sweep(job, seen, why="ccbridge stop") if "killed pid" in x] + jobunit.finish(job)
    return done or ["nothing was running"]


def _kill(pid, sig):
    """Signal `pid`; False when it is already gone (it can end between the liveness check and the signal)."""
    try:
        return os.kill(pid, sig) is None
    except ProcessLookupError:
        return False
