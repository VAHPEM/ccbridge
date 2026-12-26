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

Linux, when the adopter dies. The kernel gives the orphans of a dead subreaper to its nearest living ancestor
that is a subreaper, else to pid 1. Ancestors are only ever lost, never gained, so the new parent is pid 1 or one of the
ancestors the adopter had when the runner looked (meta `adopter_above`). /proc does not say which of those is a subreaper, nor
whether a child was born to its parent or adopted: a terminal in that chain has children of its own that look like strays. So
the runner takes notes (`Watch`, every WATCH_EVERY seconds), by pid + start:
- while the adopter lives the kernel passes nobody on: its children that the directory rule would kill are the job's (meta
  `adopter_held`), those of its ancestors are not (meta `adopter_others`);
- when the runner itself was passed on, whoever took it takes the job's later orphans too: that one is the adopter from now on.
Both sweeps, the runner's own and that of `jobs.stop` after the runner died, then go by the same rule:
- killed   by the directory rule: a child of the adopter while it lives, as ever; once it is gone only one in `adopter_held`,
           whoever is its parent now;
- listed   (meta `stray`, runner.log) and left alive: one in `adopter_others` that the adopter has now; and, once the adopter is gone, any other child of a
           living one of its ancestors in the job's dir: the job's, shed after the last look, or a stranger's; nothing tells
           them apart. (Under a system path and with an environment of its own: runner.log only, `jobstray`.)
What remains, as with any living adopter: a child that a new adopter itself started, in the job's dir and with an empty
environment, after the runner's last look at the old one, looks like the job's in every way and is killed.
Orphans that pid 1 or the user's `systemd --user` took are judged as ever: `procenv.adopters` knows those two.

Killing is `proctree.kill_found`: frozen by SIGSTOP, then identity-checked (pid + start time) before SIGKILL, so a
reused pid is never killed. Never killed: this process, its group, the runner, pid 0 / 1. Each kill is logged in the
job's runner.log."""
import fcntl
import functools
import os
import threading
import time

from . import bootinfo, jobstray, jobunit, proctree

WATCH_EVERY = 3.0
LOOKS = 20                       # a sweep's looks, at most


def alone(main):
    """`main(job_dir)` of a runner, for one runner of a job at a time. A second one shares the first one's meta, kill tag and
    result.json, so it ends here, before it writes, signals or sweeps anything: one plain line, exit code 1. The lock is
    `runner.lock` in the job's folder, never unlinked; the child does not inherit it, and the kernel drops it with the runner."""
    @functools.wraps(main)
    def run(job_dir):
        fd = os.open(os.path.join(job_dir, "runner.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(f"not started: another runner of the job {os.path.basename(os.path.abspath(job_dir))} lives", flush=True)
                return 1
            return main(job_dir)
        finally:
            os.close(fd)
    return run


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


def adopter(before=None):
    """The runner's meta fields {"adopter": [pid, start], "adopter_above": [[pid, start], ...]}: its parent, and that one's
    ancestors below pid 1, nearest first (None when `ps` cannot say). `jobs.spawn_runner` leaves it an orphan, so on Linux
    whoever took it (the nearest child subreaper: `systemd --user`, a container's or a supervisor's own) takes the
    job's orphans too. {} when that is pid 1 (always on macOS) or `ps` cannot say. When it ends, the kernel gives runner
    and orphans to the next one up: `Watch` and `sweep` ask again, with the fields of `before` (the meta): as ancestors are only
    ever lost, the new one's are those that followed it there. `adopter_above` None: not known, never an older adopter's list."""
    from . import jobs
    for _ in range(3):
        pid = os.getppid()
        start = jobs.proc_start(pid) if pid > 1 else None
        above = proctree.ancestry(pid) if start and proctree._linux() else None
        if os.getppid() == pid:         # else it ended meanwhile: the start time may be missing or another's
            old, me = (before or {}).get("adopter_above") or [], [pid, start]
            above = [x for x in above[1:] if x[0] > 1] if above else old[old.index(me) + 1:] if me in old else None
            return {"adopter": me, "adopter_above": above} if start else {}
    return {}


def began():
    """The runner's meta field {"runner_start": its own start as `ps` shows it}: no process of the job is older. For a sweep
    without the runner (`jobs.stop` after it died). Linux only, where `ps` counts from a boot time cut to a whole second:
    a process shows a start up to a second before the wall clock's, so `started_ts` would make a young daemon older
    than its job. macOS records the wall clock's own time."""
    from . import jobs
    return {"runner_start": jobs.proc_start(os.getpid())} if proctree._linux() else {}


def snapshot_tree(root, tag, table=None):
    """-> {pid: start} of root's descendants and the tagged processes now (root itself included). `table`: a `ps_table`."""
    table = (proctree.ps_table() or {}) if table is None else table
    pids = proctree.members(table, root, tag) | ({root} if root in table else set())
    return {p: proctree._start(table[p]) for p in pids if p in table}


class Seen(dict):
    """{pid: start} plus the child's working dir(s) `dirs` and its start `since` (epoch): `jobstray`."""
    dirs, since = (), None


class Watch:
    """While the child runs: its descendants recorded every WATCH_EVERY seconds (`seen`); at the start, the child's
    cwd and start time (a daemon that shed the job is found by those, `jobstray`). Linux: who is the job's and who is not
    around its adopter goes to the job's meta (`_note`), for a sweep after the adopter died."""

    def __init__(self, root, tag):
        self.root, self.tag, self.seen, self._stop = root, tag, Seen(), threading.Event()
        self._job = None                                # this runner's, looked up at the first `_note`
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
                table = proctree.ps_table() or {}
                self.seen.update(snapshot_tree(self.root, self.tag, table))
                self._note(table)
            except Exception:     # a failed ps, a full disk: the next round tries again
                pass

    def _note(self, table):
        """Meta `adopter_held` and `adopter_others` (module docstring): [[pid, start], ...] of the noted ones still alive; or,
        when the runner has another parent now, that one as the `adopter`. `table` was read before this call."""
        if not self.tag or not table or not proctree._linux():
            return
        if self._job is None:
            from . import jobs, tasks
            mine = (j for j in reversed(jobs.where("kill_tag", self.tag) if tasks.on() else jobs.all_jobs()) if j.meta.get("kill_tag") == self.tag)
            self._job = next((j for j in mine if j.meta.get("runner_pid") == os.getpid()), False)
        meta = self._job.meta if self._job else {}
        if not meta.get("adopter"):
            return
        if os.getppid() != meta["adopter"][0]:      # it died, maybe while `table` was read: that one proves nothing
            now = adopter(meta)
            if now:
                self._job.update(**now)
            return
        if meta.get("adopter_above") is None:       # `ps` could not say then
            now = adopter()
            if now.get("adopter") != meta["adopter"]:
                return
            if now["adopter_above"] is not None:
                self._job.update(**now)
                meta = self._job.meta
        since, dirs = jobstray.epoch(meta.get("runner_start")), [d for d in (*self.seen.dirs, meta.get("cwd")) if d]
        held = self._kept(meta, "adopter_held", table)
        held.update(jobstray.held(table, meta["adopter"], since, dirs, self.tag))
        others = {**self._kept(meta, "adopter_others", table),
                  **jobstray.others(table, meta.get("adopter_above") or [], since, self.tag)}
        found = {"adopter_held": sorted([p, st] for p, st in held.items() if others.get(p) != st),
                 "adopter_others": sorted([p, st] for p, st in others.items())}
        if any(v != (meta.get(k) or []) for k, v in found.items()):
            self._job.update(**found)

    @staticmethod
    def _kept(meta, field, table):
        return {p: st for p, st in meta.get(field) or [] if proctree._start(table.get(p) or ()) == st}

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
    since, started = getattr(seen, "since", None) or jobstray.epoch(job.meta.get("runner_start")), job.meta.get("started_ts")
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
    listed, spared, killed, failed = [], [], [], []     # spared: for the log only (Linux, `jobstray._shed`)
    try:
        takes = job.meta.get("adopter")
        if job.meta.get("runner_pid") == os.getpid():       # the runner itself: who takes its orphans now
            now = adopter(job.meta)
            if now and now["adopter"] != takes:
                takes = now["adopter"]
                try:
                    job.update(**now)                       # for the sweep of `jobs.stop`, after the runner's
                except Exception:     # noqa: BLE001 - a full disk must not cost the kill
                    pass
        # Known processes and orphans (pol-rev5 F4) in one loop: a killed one can have left an orphan, and one that ended
        # by itself inside a look can have left a child that look does not show. So a single quiet look proves nothing:
        # two in a row end it. Only a killed one is done with; one that was found and not killed (a failed `ps`) is tried again
        owed, quiet = {}, 0         # owed {pid: start}: found, not killed, and no `ps` since then showed it gone
        for _ in range(LOOKS):
            named, dead, shown = {}, {k[:2] for k in killed}, []

            def look(t):
                shown.append(True)                      # a `ps` that worked: it names every owed one still there
                out = find(t, tag, {**seen, **owed}, roots, spare) | jobunit.left_behind(job.meta, t)
                named.update({p: proctree._start(t[p]) for p in out if p in t})
                return out
            got = [k for k in proctree.kill_found(look) if k[:2] not in dead]
            killed += got
            dead |= {k[:2] for k in got}
            spared = []
            stray, listed = jobstray.strays(dirs, since, spare, tag, spared, takes, job.meta)
            stray = {p: st for p, st in stray.items() if (p, st) not in dead}
            missed = {**{p: st for p, st in named.items() if (p, st) not in dead}, **stray}
            owed = {**{p: st for p, st in owed.items() if not shown and (p, st) not in dead}, **missed}
            quiet = 0 if got or missed else quiet + 1
            if quiet == 2:
                break
        else:
            failed = [f"kill sweep ({why}): gave up after {LOOKS} looks: processes of the job may still run"]
        table = proctree.ps_table() if owed else None
        still = {p: st for p, st in owed.items() if not table or proctree._start(table.get(p) or ()) == st}
        if still:                   # however the loop ended: two looks whose `ps` failed are quiet ones too
            failed.append(f"kill sweep ({why}): found but not killed: pid {', '.join(map(str, sorted(still)))}")
        for p, st in still.items():
            if p not in {x[0] for x in listed}:
                row = (table or {}).get(p) or ()
                listed.append((p, st, row[4] if len(row) > 4 else "?"))
    except Exception as e:      # noqa: BLE001 - a sweep never fails the stop / the job's end
        failed += [f"kill sweep ({why}) failed: {type(e).__name__}: {e}"]
    lines = [f"kill sweep ({why}): killed pid {pid} ({exe or '?'}, started {st})" for pid, st, exe in killed] + failed
    if not lines and not spared:
        lines = [f"kill sweep ({why}): no process of the job left"]
    dead = {k[:2] for k in killed}                      # a last look can still show one whose kill is on its way
    listed = [x for x in listed if tuple(x[:2]) not in dead]
    left = listed + [x for x in spared if x not in listed and tuple(x[:2]) not in dead]
    lines += _left_lines(left, tag, getattr(job, "id", None) or "this job", why)
    if listed and hasattr(job, "update"):
        try:
            job.update(stray=[list(x) for x in listed])
        except Exception:     # noqa: BLE001
            pass
    log(job, lines)
    return lines
