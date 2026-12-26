# -*- coding: utf-8 -*-
"""Stopping a job (`jobs.stop`): the request in its record first, then the signals. Store on: without a server the request cannot be recorded, and
then nothing is signalled (`store.Down`). Standard library only."""
import os
import signal
import subprocess

from . import jobkill, jobs, jobunit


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


def stop(job, grace_int=20.0, grace_term=10.0):
    """Stop a job: SIGINT to the child (Claude Code ends its turn; beacon watch ends cleanly and writes its report), then
    SIGTERM to its group, SIGKILL to it and every descendant, then the job's unit if any. Returns a list of what was done."""
    job.ask_stop()
    done = []
    child = job.child_pid
    alive = bool(child) and jobs.pid_alive(child, fresh=True)
    seen = jobkill.snapshot_tree(child, job.meta.get("kill_tag")) if alive else {}   # G1: before any signal
    if child and jobs.pid_alive(child, fresh=True) and _kill(child, signal.SIGINT):
        done.append(f"SIGINT -> {child}")
        if not jobs._wait_gone(child, grace_int):
            kids = descendants(child)
            _signal_group(child, signal.SIGTERM)
            done.append(f"SIGTERM -> group {child}")
            if not jobs._wait_gone(child, grace_term):
                for p in [child] + kids + descendants(child):
                    try:
                        os.kill(p, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                done.append(f"SIGKILL -> {child} and {len(kids)} descendant(s)")
    runner = job.runner_pid
    if runner and jobs.pid_alive(runner, fresh=True) and not jobs._wait_gone(runner, 10) and _kill(runner, signal.SIGTERM):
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
