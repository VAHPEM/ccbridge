# -*- coding: utf-8 -*-
"""Stop all and `pause on` while the store's server is away (docs/design/STORE.md 3.1; config `store` on): the emergency brake ends the running
jobs all the same. For these two alone (`stopall_parts.live_jobs`, `stop_job`): everybody else reads an outage as "not known", never as this list.

- **Who runs** is read from what stays a file, `jobs/<id>/runner.pid` of this ccbridge home: a process that lives now, whose command line is that very
  job's runner and whose start is the one the runner wrote into its `runner.lock` (`note_start`). A pid that was given to another process fits
  neither. Whose the job is cannot be asked and need not be: a
  home and its processes are one person's, another person's runs are in another home. One read for each folder and one `ps` for all: old folders cost nothing more.
- **A folder without a runner yet** counts while it is `YOUNG`: a start may be under way. The request waits there, and its runner starts no child.
- **The stop**: the request as the file `stop.requested` (`Job.stop_asked` reads it too), then the signals of `jobstop.stop`. The child's pid is in the row,
  so it is found as the runner's child, and SIGINT goes to the runner, which passes it on. The runner records the end, `stopped`, in the spool.
Standard library only."""
import contextlib
import os
import signal
import time

from . import brake_people, config, jobkill, jobs, jobstop, jobunit, orch_base, proctree, store_door_switch, store_freeze

ASKED, LOCK = "stop.requested", "runner.lock"
YOUNG, START_WAIT, RUNNER_WAIT = 600.0, 5.0, 20.0       # seconds: a start under way; for its runner to come; for a runner to record its end
NOTE = "the store does not answer: the running jobs were found by their process files, everybody's"
NOTE_DOOR = "the store does not answer: the running jobs were found by the process files of this home"
NOTES = (NOTE, NOTE_DOOR)


def note_start(job):
    """The runner's first step: its pid and start time, beside `runner.pid`, which the detach stub writes without a start time."""
    with contextlib.suppress(OSError), open(job.p(LOCK), "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}\t{jobs.proc_start(os.getpid()) or ''}\n")


def _noted(job):
    try:
        pid, _, start = job.p(LOCK).read_text(encoding="utf-8").strip().partition("\t")
    except (OSError, ValueError):
        return "", ""
    return pid, start


def _pid(job):
    try:
        pid = job.runner_pid
        proctree.probe(pid or 0)
        return pid if pid and pid > 1 else None
    except (OSError, OverflowError):                    # none, gone, or another user's: never our runner
        return None


def running(some):
    """{job id: (pid, start)} of the jobs `some` whose runner lives. RuntimeError: `ps` could not say."""
    pids = {j: p for j in some for p in [_pid(j)] if p}
    rows = jobs._ps_rows(["-p", ",".join(map(str, sorted(set(pids.values()))))]) if pids else {}
    if rows is None:
        raise RuntimeError("ps failed: could not look which runners live")
    out = {}
    for j, pid in pids.items():
        row, (noted, start) = rows.get(pid), _noted(j)
        if not row or row[0].startswith("Z") or start and noted == str(pid) and start != row[1]:
            continue
        if row[2].rstrip().endswith(f" _runner {j.dir}") or jobs._unreadable(pid, row) and start and noted == str(pid):
            out[j.id] = (pid, row[1])
    return out


def _starting(job):
    """No runner yet, its folder is young, its start was not given up, and no brake was here before."""
    try:
        return not job.p("runner.pid").exists() and not job.p(ASKED).exists() and not job.p(jobs.GIVEN_UP).exists() and abs(time.time() - job.dir.stat().st_mtime) < YOUNG
    except OSError:
        return False


def live():
    """[job] that run or are being started, by id."""
    root = config.jobs_dir()
    try:
        every = [jobs.Job(root / e.name) for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return []
    have = running(every)
    return sorted((j for j in every if j.id in have or _starting(j)), key=lambda j: j.id)


def _there(who):
    """Those of {pid: start} that still live."""
    rows = jobs._ps_rows(["-p", ",".join(map(str, who))]) if who else {}
    return who if rows is None else {p: s for p, s in who.items() if p in rows and rows[p][1] == s and not rows[p][0].startswith("Z")}


def _gone(who, seconds):
    end = time.monotonic() + seconds
    while _there(who):
        if time.monotonic() >= end:
            return False
        time.sleep(0.25)
    return True


def stop(job, grace_int=20.0, grace_term=10.0):
    """End this job without the store. -> what was done. RuntimeError: `ps` could not say whether it runs, or its worker did not end."""
    kept, starting = True, _starting(job)
    try:
        store_freeze.put_text(job.p(ASKED), jobs.now_iso() + "\n")
    except (OSError, orch_base.OrchestratorError):                     # no disk, or an import: the signals end it all the same
        kept = False
    until = time.monotonic() + START_WAIT
    while not (who := running([job]).get(job.id)) and starting and time.monotonic() < until:
        time.sleep(0.1)
    if not who:
        return ["nothing was running"]
    runner, table = dict([who]), proctree.ps_table()
    if table is None:
        raise RuntimeError("ps failed: could not look at the job's processes")
    pid, unit = who[0], dict(jobunit.fields(job.id, who[0]), runner_pid=who[0])
    mine = table.get(pid) or (None, None)
    kids = {p: row[2] for p, row in table.items() if row[0] == pid and row[1] != mine[1]}       # a session of its own: the child
    seen = {**kids, **{p: table[p][2] for k in kids for p in proctree.members(table, k, None)}}
    tag = next(iter(sorted({t for k in kids for t in table[k][3]} - set(mine[3] if len(mine) > 3 else ()))), None)
    done = []
    if kids:                                            # none: the runner reads the request before and after it starts one
        jobstop._kill(pid, signal.SIGINT)
        done.append(f"SIGINT -> runner {pid}, for {', '.join(map(str, kids))}")
        if not _gone(kids, grace_int):
            for k in _there(kids):
                jobstop._signal_group(k, signal.SIGTERM)
                done.append(f"SIGTERM -> group {k}")
            _gone(kids, grace_term)

    def left(t):
        return jobkill.find(t, tag, seen, list(_there(kids)), (pid,)) | jobunit.left_behind(unit, t)
    if _there(kids) or not _gone(runner, RUNNER_WAIT / 2):      # a daemon that holds the worker's output keeps the runner too
        done += [f"killed pid {p} ({exe or '?'})" for p, _, exe in proctree.kill_found(left)]
        _gone(runner, RUNNER_WAIT)
    if _there(runner):
        done.append(f"runner {pid} still lives")
        if kept and unit.get("unit"):                   # there is a disk, so the end would be in the spool: this runner hangs
            from . import autostart_linux
            autostart_linux.systemctl("stop", unit["unit"])
            done.append(f"stopped unit {unit['unit']}")
    jobkill.log(job, [f"stopped while the store is away: {x}" for x in done])
    if _there(kids):
        raise RuntimeError(f"its worker (pid {', '.join(map(str, _there(kids)))}) did not end")
    return done


def listed():
    """`stopall_parts.live_jobs`: the store's answer, or without one what the files say, each item marked `brake`."""
    from . import orch_base, tasks
    try:
        return [{"job": j.id, "task": j.meta.get("task")} for j in jobs.active_jobs() if brake_people.own_job(j.meta)]
    except orch_base.OperationFailed as e:
        if not tasks.on():
            raise
        try:
            note = NOTE_DOOR if store_door_switch.away() else NOTE
            return [{"job": j.id, "task": None, "brake": note} for j in live()]
        except (OSError, RuntimeError) as why:          # nobody could look: the store's error stands, and Stop all looks again
            raise type(e)(f"{e}; {why}") from None


def instead(job, x, e):
    """The store's error `e` came when the item `x` was to be stopped -> `x`: it is on the list, whether or not it had just ended."""
    from . import tasks
    if not tasks.on():
        raise e
    try:
        stop(job)
    except RuntimeError as why:
        raise type(e)(f"{e}; {why}") from None
    return x


def item(x):
    """-> (the list's item `x` of a job, why there is nothing to bring back or None). One that was found without the store gets its task now, and
    may have ended by itself just then. Raises while the store is away."""
    from . import tasks
    if x.get("task") or not tasks.on():
        return dict(x), None
    job = jobs.Job(config.jobs_dir() / x["job"])
    x, st = dict(x, task=job.meta.get("task")), job.status() if job.known else None
    if st is None or st == "failed" and job.runner_pid is None:
        return x, f"job {job.id} never began"
    return x, f"job {job.id} had ended by itself" if st == "done" else None


def unknown(kind, x):
    """The store does not say how the job `x` is."""
    from . import orch_base, tasks
    try:
        return kind == "jobs" and tasks.on() and jobs.Job(config.jobs_dir() / x["job"]).status() is None
    except orch_base.OperationFailed:
        return True


def ended(x):
    """The job `x` was not stopped by anybody: it ended by itself. The store is away: not known, so it stays listed."""
    from . import orch_base
    try:
        return jobs.Job(config.jobs_dir() / x["job"]).status() != "stopped"
    except orch_base.OperationFailed:
        return False
