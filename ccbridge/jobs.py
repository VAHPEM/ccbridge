# -*- coding: utf-8 -*-
"""Job directories, metadata, process liveness and stopping.

One job = one detached runner process = one `claude -p` invocation (kind "claude") or one
`beacon watch` (kind "beacon"). Layout of ~/.ccbridge/jobs/<id>/:

    meta.json       what was asked: kind, cwd, title, session, mode, command (written by the CLI
                    at creation, then by the runner only)
    brief.md        the prompt sent to Claude Code (kind claude) / checklist.md (kind beacon)
    runner.pid      pid of the runner (written once by the CLI, read by everyone)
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
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

from . import config

ACTIVE = ("starting", "running")


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def slug(text, n=32):
    s = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()
    return s[:n].strip("-") or "job"


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return default


def read_pid(path):
    try:
        return int(Path(path).read_text().strip() or 0) or None
    except (FileNotFoundError, ValueError):
        return None


def pid_alive(pid, expect=None):
    """True if `pid` is a live (non-zombie) process. With `expect`, its command line must also
    contain that text, so a pid the system reused for something else does not count."""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        if expect is None:
            return True
    try:
        out = subprocess.run(["ps", "-o", "stat=,command=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    if not out or out.split(None, 1)[0].startswith("Z"):
        return False
    return expect is None or expect in out


def descendants(pid):
    """All descendant pids of `pid` (children first), from one `ps` snapshot."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, todo = [], list(kids.get(pid, []))
    while todo:
        p = todo.pop(0)
        if p in found or p == pid:
            continue
        found.append(p)
        todo.extend(kids.get(p, []))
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

    def status(self):
        """Recorded status, corrected when the runner died without recording its end."""
        m = self.meta
        st = m.get("status", "unknown")
        if st in ACTIVE and not pid_alive(self.runner_pid, expect=self.id):
            if st == "starting" and time.time() - float(m.get("created_ts") or 0) < 20:
                return "starting"
            return "lost"
        return st

    def elapsed(self):
        m = self.meta
        start = float(m.get("started_ts") or m.get("created_ts") or time.time())
        end = float(m.get("ended_ts") or time.time())
        return max(0.0, end - start)


def new_job(title, kind, **meta):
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


def spawn_runner(job):
    """Start the detached runner for `job` (new session, no inherited pipes); records runner.pid."""
    import sys
    env = dict(os.environ)
    root = str(config.repo_root())
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    with open(job.p("runner.log"), "ab") as log:
        p = subprocess.Popen([sys.executable, "-m", "ccbridge", "_runner", str(job.dir)], cwd=str(job.dir),
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                             start_new_session=True, close_fds=True)
    job.p("runner.pid").write_text(f"{p.pid}\n")
    return p.pid


def proc_start(pid):
    """When process `pid` started, as `ps` reports it (to tell a process from a later one that reuses its
    pid), or None when there is no such process or `ps` cannot say."""
    if not pid:
        return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out or None


def _runner_in_ps(job):
    """A runner process for `job` in a fresh `ps` (the runner's command line ends with the job's dir)."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "stat=,command="], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    tail = f"_runner {job.dir}"
    return any(not ln.split(None, 1)[0].startswith("Z") and ln.rstrip().endswith(tail)
               for ln in out.splitlines() if ln.strip())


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
    starter = m.get("starter_pid")
    if starter and pid_alive(starter):
        want, now = m.get("starter_start"), proc_start(starter)
        if not want or not now or want == now:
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
    return [j for j in all_jobs() if j.status() in ACTIVE]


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
        if not pid_alive(pid):
            return True
        time.sleep(0.25)
    return not pid_alive(pid)


def _signal_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def stop(job, grace_int=20.0, grace_term=10.0):
    """Stop a job: SIGINT to the child (Claude Code ends its turn; beacon watch ends cleanly and
    writes its report), then SIGTERM to its process group, then SIGKILL to it and every
    descendant. Returns a list of what was done."""
    job.p("stop.requested").write_text(now_iso() + "\n")
    done = []
    child = job.child_pid
    if child and pid_alive(child) and _kill(child, signal.SIGINT):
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
    if runner and pid_alive(runner) and not _wait_gone(runner, 10) and _kill(runner, signal.SIGTERM):
        done.append(f"SIGTERM -> runner {runner}")
    return done or ["nothing was running"]


def _kill(pid, sig):
    """Signal `pid`; False when it is already gone (it can end between the liveness check and the signal)."""
    try:
        os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return False
