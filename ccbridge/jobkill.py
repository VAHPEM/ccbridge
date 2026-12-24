# -*- coding: utf-8 -*-
"""Every process a job started dies with the job (G1): on `ccbridge stop` and when the job ends by itself.

Claude Code runs a background Bash command (`run_in_background`) in a shell of its own process group; when the
session ends, that shell and its children are re-parented to pid 1 and keep running. Who counts as the job's:

- tag      the runner puts a kill tag (`proctree.TAG_VAR`, meta `kill_tag`) into the child's environment; every
           process that inherited it is the job's, re-parented or not. macOS hides the environment of platform
           binaries (`/bin/zsh`, `/bin/sleep`) from `ps -E`, hence:
- seen     the runner's watch records the child's descendants (pid, start time) every few seconds while the job
           runs, and `jobs.stop` records them before its first signal: a process seen there and still alive with
           the same start time is the job's, re-parented or not;
- group    every process in the process group of one of those (a background shell's group: its children);
- tree     the descendants of all of them;
- stray    an orphan (ppid 1, or the child subreaper that took the runner: `adopter`) of this user started at or after the child whose cwd is inside the job's dir (the
           child's cwd, the job's `cwd`): a daemon that cleared its environment and left the session (pol-rev5 F4,
           `jobstray`; Linux: only when its environment is empty). One that also left the job's dir is not killed, only
           listed (meta `stray`, runner.log, `doctor`, `board`): closing that gap needs root.

Killing is `proctree.kill_found`: frozen by SIGSTOP, then identity-checked (pid + start time) before SIGKILL, so a
reused pid is never killed. Never killed: this process, its group, the runner, pid 0 / 1. Each kill is logged in the
job's runner.log."""
import os
import threading
import time

from . import bootinfo, jobstray, proctree

WATCH_EVERY = 3.0


def _group_mates(table, pids, spare):
    groups = {table[p][1] for p in pids if p in table} - spare
    return {p for p, row in table.items() if row[1] in groups}


def find(table, tag, seen, roots=(), spare_pids=()):
    """The job's processes in `table` (module docstring). `seen`: {pid: start}; `roots`: live pids whose
    descendants count (the child)."""
    spare = {0, 1, os.getpid(), *spare_pids}
    spare_groups = {0, 1, os.getpgrp()} | {table[p][1] for p in spare_pids if p in table}
    out = set(proctree.members(table, None, tag)) if tag else set()
    out |= {p for p, st in seen.items() if p in table and st and proctree._start(table[p]) == st}
    for r in roots:
        if r in table:
            out |= proctree.members(table, r, None) | {r}
    for _ in range(3):        # groups bring members whose children count, and so on (bounded)
        grown = out | _group_mates(table, out, spare_groups)
        for p in list(grown - out):
            grown |= proctree.members(table, p, None)
        if grown == out:
            break
        out = grown
    return out - spare


def adopter():
    """The runner's meta field {"adopter": [pid, start]}: its parent. `jobs.spawn_runner` leaves it an orphan, so on Linux
    whoever took it (the nearest child subreaper: `systemd --user`, a container's or a supervisor's own) takes the
    job's orphans too. {} when that is pid 1 (always on macOS) or `ps` cannot say. When it ends, the kernel gives runner
    and orphans to the next one up: `sweep` asks again."""
    from . import jobs
    for _ in range(3):
        pid = os.getppid()
        start = jobs.proc_start(pid) if pid > 1 else None
        if os.getppid() == pid:         # else it ended meanwhile: the start time may be missing or another's
            return {"adopter": [pid, start]} if start else {}
    return {}


def snapshot_tree(root, tag):
    """-> {pid: start} of root's descendants and the tagged processes now (root itself included)."""
    table = proctree.ps_table() or {}
    pids = proctree.members(table, root, tag) | ({root} if root in table else set())
    return {p: proctree._start(table[p]) for p in pids if p in table}


class Seen(dict):
    """{pid: start} plus the child's working dir(s) `dirs` and its start `since` (epoch): `jobstray`."""
    dirs, since = (), None


class Watch:
    """While the child runs: its descendants recorded every WATCH_EVERY seconds (`seen`); at the start, the child's
    cwd and start time (a daemon that shed the job is found by those, `jobstray`)."""

    def __init__(self, root, tag):
        self.root, self.tag, self.seen, self._stop = root, tag, Seen(), threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        try:
            row = (proctree.ps_table() or {}).get(self.root)
            self.seen.since = jobstray.epoch(proctree._start(row)) if row else None
            self.seen.dirs = tuple(jobstray.cwds([self.root]).values())
        except Exception:     # noqa: BLE001 - no cwd / start: only the tag, the watch and the groups count
            pass
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.wait(WATCH_EVERY):
            try:
                self.seen.update(snapshot_tree(self.root, self.tag))
            except Exception:     # a failed ps: the next round tries again
                pass

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=WATCH_EVERY + 15)
        return self.seen


def log(job, lines):
    if not lines:
        return
    try:
        with open(job.p("runner.log"), "a", encoding="utf-8") as fh:
            for line in lines:
                fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError:
        pass


def _left_lines(listed, tag, job_id, why):
    """One `LEFT` line per listed process, saying whether its environment carries this job's kill tag."""
    try:
        ents = jobstray.attribute([{"pid": p, "start": st, "cmd": cmd, "jobs": [job_id]} for p, st, cmd in listed],
                                  tags={tag: job_id} if tag else {}) if listed else []
    except Exception:     # noqa: BLE001 - the attribution is information only
        ents = [{"pid": p, "start": st, "cmd": cmd, "attr": ("unknown",)} for p, st, cmd in listed]
    where = "" if proctree._linux() else "outside its dir, "       # Linux: it can be in the dir (`jobstray._shed`)
    return [f"kill sweep ({why}): LEFT pid {e['pid']} (started {e['start']} while the job ran, {where}not "
            f"killed; {jobstray.attr_text(e['attr'])}): {e['cmd'][:120]}" for e in ents]


def sweep(job, seen=None, roots=(), why="job ended"):
    """Kill every process of the job still alive; -> the lines logged."""
    tag = job.meta.get("kill_tag")
    dirs = [d for d in tuple(getattr(seen, "dirs", ())) + (job.meta.get("cwd"),) if d]
    since, started = getattr(seen, "since", None), job.meta.get("started_ts")
    try:
        if not since and started is not None:
            # the wall clock's, while start times go by the boot's first clock (`proctree.steady`): the later of the
            # two readings, so a process older than the job is never taken for the job's
            since = float(started) + max(bootinfo.clock_shift(), 0)
        since = int(float(since)) if since is not None else None        # ps start times are whole seconds
    except (TypeError, ValueError):
        since = None
    seen = dict(seen or {})
    if not tag and not seen and not roots:
        return []
    spare = [p for p in (job.meta.get("runner_pid"),) if p and p != os.getpid()]
    listed, spared = [], []             # spared: for the log only (Linux, `jobstray._shed`)
    try:
        takes = job.meta.get("adopter")
        if job.meta.get("runner_pid") == os.getpid():       # the runner itself: who takes its orphans now
            now = adopter()
            if now and now["adopter"] != takes:
                takes = now["adopter"]
                try:
                    job.update(**now)                       # for the sweep of `jobs.stop`, after the runner's
                except Exception:     # noqa: BLE001 - a full disk must not cost the kill
                    pass
        stray, listed = jobstray.strays(dirs, since, spare, tag, spared, takes)     # pol-rev5 F4
        seen.update({p: st for p, st in stray.items() if p not in seen})
        killed = proctree.kill_found(lambda t: find(t, tag, seen, roots, spare))
    except Exception as e:      # noqa: BLE001 - a sweep never fails the stop / the job's end
        lines = [f"kill sweep ({why}) failed: {type(e).__name__}: {e}"]
    else:
        lines = [f"kill sweep ({why}): killed pid {pid} ({exe or '?'}, started {st})" for pid, st, exe in killed]
        if not lines and not spared:
            lines = [f"kill sweep ({why}): no process of the job left"]
    left = listed + [x for x in spared if x not in listed]
    lines += _left_lines(left, tag, getattr(job, "id", None) or "this job", why)
    if listed and hasattr(job, "update"):
        try:
            job.update(stray=[list(x) for x in listed])
        except Exception:     # noqa: BLE001
            pass
    log(job, lines)
    return lines
