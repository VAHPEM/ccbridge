# -*- coding: utf-8 -*-
"""Job directories, metadata, process liveness and stopping.

One job = one detached runner process = one `claude -p` invocation (kind "claude") or one
`beacon watch` (kind "beacon"). Layout of ~/.ccbridge/jobs/<id>/:

    meta.json       what was asked: kind, cwd, title, session, mode, command (CLI at creation, then runner)
    meta.lock       the flock every read-modify-write of meta.json holds (`Job.update`)
    brief.md        the prompt sent to Claude Code (kind claude) / checklist.md (kind beacon)
    runner.pid      pid of the runner (written once at the start, read by everyone); runner.lock: held while it lives
    child.pid       pid of claude / beacon watch (written once by the runner); stream.jsonl: Claude Code's output (kind claude)
    watch.out       beacon watch's stdout (kind beacon)
    stderr.log      the child's stderr
    runner.log      the runner's own log
    result.json     the outcome, written by the runner when the child exits
    stop.requested  created by `ccbridge stop`
"""
import contextlib
import fcntl
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import accounts, config, procenv, proctree, stopall, store_freeze, watch_round

ACTIVE = ("starting", "running")
GIVEN_UP = "start.failed"                # `jobfind.give_up`


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def slug(text, n=32):
    s = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()
    return s[:n].strip("-") or "job"


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    with store_freeze.write(path):
        with open(tmp, "w", encoding="utf-8", errors="backslashreplace") as fh:     # a lone surrogate: its JSON escape
            json.dump(obj, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)


@contextlib.contextmanager
def locked(path):
    """An exclusive flock on `path` (created) for a read-modify-write of the file beside it; the kernel drops it
    when the descriptor closes, on every path and when the process dies. Innermost lock: nothing else is taken
    while it is held (`Job.update`, `Task.update`)."""
    with store_freeze.write(path):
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
        if r.returncode not in (0, 1) or r.returncode and r.stderr.strip() or args[0] == "-A" and not r.stdout.strip():
            return None                      # it could not look (no /proc, no memory); 1 without a word: no such process
    except (OSError, subprocess.SubprocessError):
        return None
    rows = {}
    for ln in r.stdout.splitlines():
        f = ln.split(None, 7)            # pid, stat, lstart (5 words: "Sat Nov 21 21:03:06 2026"), command
        if len(f) >= 7 and f[0].isdigit():
            rows[int(f[0])] = (f[1], fix(f[2:7]), f[7] if len(f) > 7 else "")
    return procenv.named(rows, 2) if args[0] in ("-p", "-q") else rows  # `-A`: the board's polls, its kernel threads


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


def _unreadable(pid, row):
    """`ps` shows `(name)` when it cannot read a process's arguments (right after its exec), `[name]` while it exits:
    such a row cannot say whose process it is. One that has ended by now (a zombie, gone) is no such row."""
    text = row[2].strip()
    return text.startswith("(") and text.endswith(")") or text.startswith("[") and procenv.ending(pid)


def _row(pid, expect=None, fresh=False):
    """(stat, lstart, command) of `pid`: from the snapshot when it has a matching row (not with `fresh`), else from
    its own `ps`; None when there is no such process, False when ps cannot say (ps failed, no row for one that lives, or with `expect` the
    arguments stayed unreadable over a few tries: never memoised, the next check asks again). Only a row whose
    arguments were read is stored back into the snapshot (a mismatching one = pid reused, definitive)."""
    table = None if fresh else _table()
    if table is not None and pid in table and (expect is None or expect in table[pid][2] or pid in _SNAP["fresh"]) \
            and watch_round.same(pid, table[pid][1], _SNAP["fresh"].get(pid, _SNAP["taken"])) is not False:
        return table[pid]                # still that process: not ended, not a zombie, its pid not reused
    at = time.time()
    for attempt in range(UNREADABLE_TRIES):
        rows = _ps_rows(["-q", str(pid)])  # Linux procps reads every process for `-p`; `-q` asks for this one only
        if rows is None:
            return False
        row = rows.get(pid)
        if not proctree._exists(pid) if row is None else expect is None or not _unreadable(pid, row):
            break                        # no row, yet `probe` finds it: ps could not look and did not say so
        if attempt + 1 == UNREADABLE_TRIES:
            return False
        time.sleep(0.05)
    if table is not None and row is not None and not _unreadable(pid, row):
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


def _on():
    from . import tasks
    return tasks.on()


def _store():
    from . import store_jobs            # store on only
    return store_jobs


class Job:
    """One job. What it is stands in its folder's files, or with config `store` on in its row of `jobs` (`store_jobs`): only this class
    knows which. Transcripts, logs and runner.pid are files in both."""
    at = None            # store on: where a list showed it (`store_jobs.every`)

    def __init__(self, path):
        self.dir = Path(path)
        self.id = self.dir.name

    def p(self, name):
        return self.dir / name

    def own(self):
        """The first step of the job's runner. False: this process must start nothing (`store_jobrun.begin`)."""
        if _on():
            from . import store_jobrun
            return store_jobrun.begin(self)
        return True

    @property
    def known(self):
        """There is a record of this job."""
        return bool(_store().known([self.id])) if _on() else self.p("meta.json").exists()

    @property
    def meta(self):
        return _store().meta(self) if _on() else read_json(self.p("meta.json"), {}) or {}

    def update(self, **fields):
        return _store().update(self, fields) if _on() else self.change(lambda m: m.update(fields))

    def change(self, fn):
        """`fn(meta)` changes the meta in place, under its lock: two writers (runner, `stop` / fail_job) never drop a field. False from it:
        nothing is written. -> the meta."""
        if _on():
            return _store().change(self, fn)
        with locked(self.p("meta.lock")):
            m = self.meta
            if fn(m) is not False:
                write_json(self.p("meta.json"), m)
        return m

    @property
    def result(self):
        return _store().result(self) if _on() else read_json(self.p("result.json"))

    def end(self, status, result=None, **fields):
        """The job is over. `result` None: the one there is stays."""
        fields = dict({"ended": now_iso(), "ended_ts": time.time()}, **fields)
        if _on():
            _store().end(self, status, result, fields)
            return
        if result is not None:
            write_json(self.p("result.json"), result)
        self.update(status=status, **fields)

    @property
    def stop_asked(self):
        return self.p("stop.requested").exists() or _on() and bool(_store().hidden(self, "stop_requested"))      # store on: the file is `jobbrake`'s

    def ask_stop(self):
        if _on():
            _store().ask_stop(self, now_iso())
        else:
            store_freeze.put_text(self.p("stop.requested"), now_iso() + "\n")

    @property
    def touched(self):
        """When its record last changed, in seconds; None: there is none."""
        if _on():
            return _store().touched(self)
        try:
            return os.stat(self.p("meta.json")).st_mtime
        except FileNotFoundError:
            return None

    @property
    def runner_pid(self):
        return read_pid(self.p("runner.pid"))

    @property
    def child_pid(self):
        return _store().hidden(self, "child_pid") if _on() else read_pid(self.p("child.pid"))

    @child_pid.setter
    def child_pid(self, pid):
        if _on():
            _store().update(self, {"child_pid": pid})
        else:
            store_freeze.put_text(self.p("child.pid"), f"{pid}\n")

    def status(self, m=None):
        """Recorded status, corrected when the runner died without recording its end. `m`: its meta, already read. A
        runner found gone sends the meta to be read once more: one that recorded its end and exited after `m` was
        read ended as recorded, never `lost`."""
        m = self.meta if m is None else m
        st = m.get("status", "unknown")
        if st in ACTIVE and _on() and _store().elsewhere(m):
            return st
        runner = self.runner_pid or m.get("runner_pid")
        if st in ACTIVE and not pid_alive(runner, expect=self.id):
            # no runner yet, its starter is at work (beacon's first steps): asked first, so what a starter that ended recorded is read below
            starts = st == "starting" and (time.time() - float(m.get("created_ts") or 0) < (60 if _on() and not runner else 20) or not runner and starter_alive(m))
            again = _store().again(self) if _on() else self.meta    # the runner may have recorded its end and exited since `m` was read
            if again.get("status", st) not in ACTIVE:
                return again["status"]
            late = None if starts or runner else self.runner_pid or again.get("runner_pid")     # spawned since, and its starter has gone
            return "starting" if starts else again.get("status", st) if late and pid_alive(late, expect=self.id, fresh=True) else "lost"
        return st

    def elapsed(self):
        m = self.meta
        start = float(m.get("started_ts") or m.get("created_ts") or time.time())
        end = float(m.get("ended_ts") or time.time())
        return max(0.0, end - start)


def new_job(title, kind, **meta):
    stopall.refuse(bare=not meta.get("task"))     # Stop all: no job of any kind; a pause: no bare job (a task queues)
    meta, root = dict(meta, **accounts.job_fields(meta)), config.jobs_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = time.strftime("%Y%m%d-%H%M%S") + "-" + slug(title)
    for i in range(100):
        d = root / (base if i == 0 else f"{base}-{i}")
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            continue
        job = Job(d)
        m = dict(meta, id=job.id, kind=kind, title=title, status="starting", created=now_iso(), created_ts=time.time())
        if not _on():
            write_json(job.p("meta.json"), m)
        elif not _store().begin(job, m):
            continue
        return job
    raise RuntimeError("could not allocate a job directory")


# spawn_runner's first process: starts the runner in a session of its own, writes its pid (argv 1) and ends
_DETACH = ("import subprocess, sys; p = subprocess.Popen(sys.argv[2:], start_new_session=True); "
           "open(sys.argv[1], 'w').write(f'{p.pid}\\n'); p.returncode = 0")


def spawn_runner(job):
    """Start `job`'s detached runner; records runner.pid -> its pid (`jobfind.spawn_runner`)."""
    from . import jobfind
    return jobfind.spawn_runner(job)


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
    for table in (_table(), procenv.named(_ps_rows(["-A"]), 2)):
        if table and any(not st.startswith("Z") and cmd.rstrip().endswith(tail) for st, _, cmd in table.values()):
            return True
    return False


def starter_alive(m):
    """The ccbridge process that created the job (meta `starter_pid`) still lives: same pid, same start time; and has not given the start up."""
    starter = m.get("starter_pid")
    if not starter or not pid_alive(starter) or (config.jobs_dir() / str(m.get("id")) / GIVEN_UP).exists():
        return False
    want, now = m.get("starter_start"), proc_start(starter)
    return not want or not now or " ".join(want.split()) == " ".join(now.split())


def holds_now(job):
    """The resources `job` holds right now: its recorded `holds` (store on: its rows in `holds`) while it is live, else []. Live = recorded as
    starting / running AND its runner is alive (runner.pid or its meta's, with the job id on its command line), before that its
    starter (same pid, same start time). A job that ended however it ended (killed runner, reboot) holds nothing."""
    m = job.meta
    holds = _store().holds(job) if _on() else list(m.get("holds") or [])
    return holds if holds and lives_here(job, m) else []


def lives_here(job, m):
    """`holds_now`'s rule; `m`: the job's meta. Another machine's job counts by its row alone."""
    if _on() and _store().elsewhere(m):
        return True
    if m.get("status") not in ACTIVE:
        return False
    pid = job.runner_pid or m.get("runner_pid")
    if pid:
        return pid_alive(pid, expect=job.id)
    # the starter is gone: a runner it spawned just before dying, before runner.pid / meta named it
    return starter_alive(m) or _runner_in_ps(job)


def all_jobs():
    root = config.jobs_dir()
    if _on():
        return _store().every(lambda i: Job(root / i))
    if not root.is_dir():
        return []
    return sorted((Job(d) for d in root.iterdir() if d.is_dir() and (d / "meta.json").exists()),
                  key=lambda j: j.id)


def where(key, value):
    """The jobs whose meta says `key`: `value` (a text), by id."""
    if _on():
        return _store().where(lambda i: Job(config.jobs_dir() / i), key, value)
    return [j for j in all_jobs() if j.meta.get(key) == value]


def recorded_live():
    """[(job, its meta)] of the jobs recorded as starting / running, dead ones too. Store on: one question; no answer raises, it is never []."""
    if _on():
        return _store().live(lambda i: Job(config.jobs_dir() / i))
    return [(j, m) for j, m in ((j, j.meta) for j in all_jobs()) if m.get("status") in ACTIVE]


def active_jobs():
    """Jobs recorded as starting / running whose runner (or starter) still lives; an ended job costs one meta read (store on: nothing)."""
    return [j for j, m in recorded_live() if j.status(m) in ACTIVE]


def active_job_in(cwd, exclude=None):
    """The running job whose working directory is `cwd` (one job per working tree), or None."""
    want = os.path.realpath(cwd)
    for j in active_jobs():
        if j.id != exclude and os.path.realpath(j.meta.get("cwd") or "") == want:
            return j
    return None


def resolve(ref=None):
    """A job by id, unique id prefix, unique substring, or the newest one (`jobfind.resolve`)."""
    from . import jobfind
    return jobfind.resolve(ref)


def _wait_gone(pid, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if not pid_alive(pid, fresh=True):
            return True
        time.sleep(0.25)
    return not pid_alive(pid, fresh=True)


def stop(job, grace_int=20.0, grace_term=10.0):
    """Stop a job. Returns a list of what was done (`jobstop.stop`)."""
    from . import jobstop
    return jobstop.stop(job, grace_int, grace_term)
