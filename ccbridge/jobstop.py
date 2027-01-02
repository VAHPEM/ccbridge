# -*- coding: utf-8 -*-
"""Stopping a job (`jobs.stop`): the request in its record first, then the signals. Store on: without a server the request cannot be recorded, and
then nothing is signalled (`store.Down`). The same when the process list cannot be read: nobody can say whose a process number is now.
Standard library only."""
import contextlib
import os
import signal
import subprocess

from . import jobbrake, jobkill, jobs, jobunit, orch_base, proctree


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


def _signal_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


class Blind(orch_base.OperationFailed):
    """Nobody can say whose the job's process numbers are now."""


def _blind(job, done):
    return Blind(f"cannot tell whether job {job.id} still runs: the process list cannot be read. " + (
        f"It was asked to stop ({'; '.join(done)}), and nothing more was signalled" if done else "No signal was sent and nothing was recorded")
        + f". Once `ps -A` works here again: `ccbridge stop {job.id}`")


def _start_of(job, pid, want="", done=()):
    """When the process `pid` started, by a look of its own; "": it is gone, or not the one that started at `want` ("": any). Nobody can
    say: `_blind`."""
    if not pid:
        return ""
    try:
        proctree.probe(pid)
    except (ProcessLookupError, PermissionError, OverflowError):        # gone, or another user's: never ours
        return ""
    row = jobs._row(pid, fresh=True)
    if row is False:
        raise _blind(job, done)
    return row[1] if row and not row[0].startswith("Z") and want in ("", row[1]) else ""


def stop(job, grace_int=20.0, grace_term=10.0):
    """Stop a job: SIGINT to the child (Claude Code ends its turn; beacon watch ends cleanly and writes its report), then
    SIGTERM to its group, SIGKILL to it and every descendant, then the job's unit if any. Returns a list of what was done. Each process is looked at before its signal
    (its start time); when that is not possible `OperationFailed`, before the first signal with the record as it was."""
    done, child, runner, noted = [], job.child_pid, job.runner_pid, jobbrake._noted(job)
    meta = job.meta                     # after the pid: the runner writes `child_start` before it
    began, ran = _start_of(job, child, meta.get("child_start") or ""), _start_of(job, runner, noted[1] if noted[0] == str(runner) else "")
    job.ask_stop()
    seen = jobkill.snapshot_tree(child, meta.get("kill_tag")) if began else {}   # G1: before any signal
    if began and _start_of(job, child, began) and _kill(child, signal.SIGINT):
        done.append(f"SIGINT -> {child}")
        if not jobs._wait_gone(child, grace_int):
            kids = jobkill.snapshot_tree(child, None)
            if _start_of(job, child, began, done):
                _signal_group(child, signal.SIGTERM)
                done.append(f"SIGTERM -> group {child}")
            if not jobs._wait_gone(child, grace_term):
                table = proctree.ps_table()
                if table is None:
                    raise _blind(job, done)
                kids.update(jobkill.snapshot_tree(child, None, table) if child in table else {})
                for p, start in kids.items():
                    if p in table and proctree._start(table[p]) == start:
                        with contextlib.suppress(ProcessLookupError, PermissionError):
                            os.kill(p, signal.SIGKILL)
                done.append(f"SIGKILL -> {child} and {len(set(kids) - {child})} descendant(s)")
    if not runner:                                      # one spawned meanwhile
        runner = job.runner_pid
        ran = _start_of(job, runner, done=done)
    if ran and not jobs._wait_gone(runner, 10) and _start_of(job, runner, ran, done) and _kill(runner, signal.SIGTERM):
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
