# -*- coding: utf-8 -*-
"""How much of the work bills the API, and what one day of it may cost (Ve, 25 Dec 2026: "50% gọi qua api", 50 USD).

Share: `with_share` picks the billing of a new task nobody named one for, once, under the lock its creation holds:
the API while its part of the day's eligible new tasks stays at or below config `api_share` (with 50: the second,
fourth ...). The day's two counts lie in `api_share.json`; the choice itself is in task.json (`billing`,
`billing_why` = SHARE) and holds for all jobs of the task.

Limit: `reserve` is asked by `billing.fields` under the start lock (`resources.lock`), for every job that would bill
the API. The day's jobs hold their ceiling (`api_reserved_usd`, config `api_job_usd_max`) while they live and their cost
once they ended (`held`); a new job starts on the API only if its own ceiling still fits under `api_day_usd_max`. A
lost job, or a killed one, keeps the larger of what can be measured and what its guard last saw; with neither, its
whole ceiling. A job counts on the day it started (`api_day`).

Ceiling: `Guard` looks at the job's live cost every LOOK_EVERY_S seconds and ends it at the ceiling, softly first. Its
task is then queued again on the subscription (`go_on`), same worktree, same ledger. On Linux the cost is the larger of the
transcripts' and what the job's relay counted (`api_relay`), and the relay lets no new request through from the ceiling on:
only the requests under way at that moment can still go over (macOS: those begun within one look and the soft end's
GRACE_S too); their cost is known only once they answer. docs/ARCHITECTURE.md "API billing: share and limit" has the numbers.

A runner that dies takes the guard along, so its child must not work on: on Linux the kernel sends it SIGINT then (`bound`),
and `end_orphans` (every `tick`, the step after a pause, each job start) ends what is still there.

Config `store` on: the day's jobs come from their table in one question, everybody's, those on another machine too
(`of_days`). A runner may not write its task there (docs/design/STORE.md 3), so `look` in `tick` does `go_on` for it.

When the API refuses the account or the key, the job ends the same way with its own reason, and the API rests: `api_rest`.

An Eureka pane is no job: its cost is neither reserved nor counted (a limit of 0 keeps panes off the API too)."""
import contextlib
import datetime
import functools
import json
import math
import os
import shutil
import signal
import sys
import time

from . import api_rest, config, jobkill, jobs, jobscan, jobtokens, localmodel, proctree, store_freeze, tasks

API, SUB = "api", "subscription"
CHOICES = (API, SUB)
SHARE = "share"                                     # task.json / meta `billing_why`: picked by the share
OFF = "api_billing is off: subscription"
FULL = "day limit reached: subscription"
CEILING = "job ceiling reached: subscription"       # task.json `billing_why` after `go_on`
LOOK_EVERY_S = 5
BLIND_LOOKS = 6         # that many looks in a row without a readable cost: the ceiling cannot be kept, so the job ends
NONE_LOOKS = 120        # ... or that many (10 min) that find no usage at all: none is normal only before the first answer
NOTE_STEP = 0.05        # USD: the live cost is written into the meta in steps of this
KEYS = {"api_share": 100, "api_day_usd_max": 50, "api_job_usd_max": 10}


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 else None


def setting(cfg, key):
    return cfg.get(key, KEYS[key])


def check_config(cfg):
    share = cfg["api_share"]
    if type(share) is not int or not 0 <= share <= 100:
        raise SystemExit("ccbridge: api_share must be a whole number from 0 to 100")
    if _num(cfg["api_day_usd_max"]) is None:
        raise SystemExit("ccbridge: api_day_usd_max must be a number of USD >= 0 (0: the API is never used)")
    if not _num(cfg["api_job_usd_max"]):
        raise SystemExit("ccbridge: api_job_usd_max must be a number of USD above 0")


def by_default(cfg):
    """Work that carries no choice (a single job, an Eureka pane, a task from before the share) bills the API: only
    with the switch on and the whole share."""
    return cfg.get("api_billing") is True and setting(cfg, "api_share") == 100 and setting(cfg, "api_day_usd_max") > 0


def today():
    return datetime.datetime.now().strftime("%Y%m%d")


# --- the share ---------------------------------------------------------------------------------------------------
def _count(change):
    """Read, change, write the day's counts under their own flock: `change(tasks, api)` -> the new two."""
    path, day = config.home() / "api_share.json", today()
    with jobs.locked(config.home() / "api_share.lock"):
        was = jobs.read_json(path, {})
        n, api = (was.get("tasks"), was.get("api")) if isinstance(was, dict) and was.get("day") == day else (0, 0)
        if type(n) is not int or type(api) is not int or not 0 <= api <= n:
            n = api = 0
        n, api = change(n, api)
        jobs.write_json(path, {"day": day, "tasks": n, "api": api})
    return day


@contextlib.contextmanager
def share_place():
    """Around a task's creation: yields `with_share`; a creation that fails gives the place it took back."""
    took = []
    try:
        yield functools.partial(with_share, _took=took)
    except BaseException:
        for day, api in took:
            with contextlib.suppress(Exception):        # the creation's own error is the one to see
                if day == today():
                    _count(lambda n, a: (max(n - 1, 0), min(max(a - api, 0), max(n - 1, 0))))
        raise


def with_share(cfg, extra, _took=None, **d):
    """`create_task`, under the lock it holds: `extra` with the new task's billing when nobody named one. `d`: what
    decides whether it may bill the API at all (task.json's own names). Not eligible: neither chosen nor counted."""
    from . import billing
    extra = dict(extra or {})
    src = dict(d, **extra)
    if extra.get("billing") in CHOICES or cfg.get("api_billing") is not True or billing.barred(cfg, src):
        return extra
    if setting(cfg, "api_share") and (rest := api_rest.closed()):       # not counted: no burst of API tasks once the rest is over
        return dict(extra, billing=SUB, billing_why=api_rest.WHY[rest["kind"]])
    take = False

    def one_more(n, api):
        nonlocal take
        take = 100 * (api + 1) <= setting(cfg, "api_share") * (n + 1)
        return n + 1, api + take
    day = _count(one_more)
    if _took is not None:
        _took.append((day, int(take)))
    return dict(extra, billing=API if take else SUB, billing_why=SHARE)


def named(d):
    """The billing of task data `d` that a person named (or its ceiling set), None when the share or the API's rest picked it."""
    return None if d.get("billing_why") in (SHARE, *api_rest.WHY.values()) else d.get("billing")


# --- what a job costs --------------------------------------------------------------------------------------------
def _dear(u):
    """A usage's tokens at the highest price of the table: for models it does not name, so a new one never counts 0."""
    top = [max(p[i] for p in jobscan.PRICES.values()) for i in range(5)]
    return (u["input"] * top[0] + u["output"] * top[1] + u["cache_read"] * top[2] + u["cache_write"] * top[4]) / 1e6


def cost(job, m, u):
    """USD this job itself spent by its usage `u`, None without one. A session's reported total holds what earlier
    jobs of a resumed session spent (`jobtokens._prior`): that is no cost of this one."""
    if u is None:
        return None
    own, prior = u["usd_own_by_session"], jobtokens._prior(job, m)
    usd = sum(max(own.get(sid, 0.0), total - (prior[sid][0] if sid in prior else 0.0))
              for sid, total in u["usd_by_session"].items())
    return max(usd, _dear(u)) if u.get("usd_note") or u["usd"] is None else usd


def _known(job, m, result, u):
    """The larger of the measured cost (else the one the result names) and what the guard last saw; None: nothing."""
    usd = cost(job, m, u)
    if usd is None and isinstance(result, dict):
        usd = _num(result.get("cost_usd"))
    seen = [x for x in (usd, _num(m.get("api_live_usd"))) if x is not None]
    return max(seen) if seen else None


def spent(job, m, st=None):
    """USD an API job has cost so far, None when nothing says so."""
    done = _num(m.get("api_usd"))
    return done if done is not None else _known(job, m, job.result, jobtokens.of_job(job, st))


def _ceiling(cfg, m):
    return _num(m.get("api_reserved_usd")) or float(setting(cfg, "api_job_usd_max"))


def held(cfg, job, m):
    """USD of the day's limit that job `job` takes now."""
    st = job.status(m)
    if st in jobs.ACTIVE:
        return max(_ceiling(cfg, m), _num(m.get("api_live_usd")) or 0.0)
    if st != "lost" and not job.child_pid:
        return spent(job, m, st) or 0.0                     # its Claude Code never started
    usd = spent(job, m, st)
    if st == "lost" and usd is not None and jobs.pid_alive(job.child_pid):
        return max(_ceiling(cfg, m), usd)                   # its runner died, the child still works
    return _ceiling(cfg, m) if usd is None or (st == "lost" and not usd) else usd


def closing(job, result):
    """Meta fields of an ended API job: its cost, in place of its reservation. `result`: what `result.json` gets."""
    m = job.meta
    if m.get("billing") != API:
        return {}
    top = {k: result[k] for k in ("api_ceiling", "api_refused") if result.get(k)}
    try:
        usd = _known(job, m, result, jobtokens.clean(result.get("usage")))
        if usd is None:
            usd = _ceiling(config.load(), m) if job.child_pid and "api_refused" not in top else 0.0
        return dict(top, api_usd=round(usd, 6))
    except Exception as e:  # noqa: BLE001 - never costs the job its end; `held` measures it then
        print(f"API cost of {job.id} not settled: {type(e).__name__}: {e}")
        return top


# --- the day ------------------------------------------------------------------------------------------------------
def of_days(days):
    """[(day, job, meta)] of the API jobs started on `days` (YYYYMMDD). Store on: also those that no list shows (a hidden
    task's, another person's): one key pays for all. No answer raises, it is never []."""
    root = config.jobs_dir()
    if not days:
        return []
    if tasks.on():              # started on a day: it ended then or later, or runs
        first = datetime.datetime.strptime(min(days), "%Y%m%d").timestamp()
        found = jobs._store().since(lambda i: jobs.Job(root / i), first, API)
    else:
        names = sorted(n for n in os.listdir(root) if n[:8] in days) if root.is_dir() else []
        found = ((j, j.meta) for j in (jobs.Job(root / n) for n in names))
    dated = ((m.get("api_day") or job.id[:8], job, m) for job, m in found if m.get("billing") == API)
    return [x for x in dated if x[0] in days]


def reserve(cfg):
    """Under the start lock: the meta fields of a job that may bill the API now, or None: the day's limit has no room
    for its ceiling."""
    limit, own, day = float(setting(cfg, "api_day_usd_max")), float(setting(cfg, "api_job_usd_max")), today()
    if limit <= 0 or sum(held(cfg, j, m) for _, j, m in of_days((day,))) + own > limit + 1e-9:
        return None
    return {"api_day": day, "api_reserved_usd": own}


def spend(days=1, now=None):
    """API jobs per day: [(YYYY-MM-DD, jobs, usd)] for the last `days` days, today first. A job counts on the day it
    started, with what it cost so far."""
    first = (now or datetime.datetime.now()).date()
    out = {(first - datetime.timedelta(days=i)).strftime("%Y%m%d"): [0, 0.0] for i in range(days)}
    for day, job, m in of_days(out):
        out[day][0] += 1
        out[day][1] += spent(job, m) or 0.0
    return [(f"{d[:4]}-{d[4:6]}-{d[6:]}", n, round(usd, 4)) for d, (n, usd) in out.items()]


# --- while a job runs, and after its ceiling ------------------------------------------------------------------------
class Guard(localmodel.Guard):
    """Ends an API job at its ceiling, or when the API refuses the account (`refused`: the kind): SIGINT, then SIGTERM to its group, then
    SIGKILL. `why`: the sentence. `relay`: the job's `api_relay.Relay`, None on macOS."""
    refused = ""

    def __init__(self, job, cfg, child, relay=None):
        super().__init__(cfg, child)
        self.job, self.meta, self.relay = job, job.meta, relay
        self.ceiling = _ceiling(cfg, self.meta)
        self.over = f"stopped at its API ceiling of ${self.ceiling:g} (config api_job_usd_max)"

    def stop(self):
        """-> why. A child that ended by itself when its relay let nothing more through ended at its ceiling, too; or by a refusal."""
        super().stop()
        if self.relay:
            self.relay.settle()         # the child ended: what its last answer was is known now
        if not self.why and self._refused(ended=True):
            self.why = self._no()
        if not self.why and self.relay and self.relay.usd >= self.ceiling:
            self.why = self.over
        return self.why

    def _refused(self, ended=False):
        self.refused = api_rest.heard(self.job, self.relay, ended)
        return self.refused

    def _no(self):
        return f"stopped, the API refused it: {api_rest.SAID[self.refused]}"

    def _run(self):
        blind, none, told = 0, 0, 0.0
        lost = "stopped: its API cost could not be read, so its ceiling could not be kept"
        while not self._done.wait(LOOK_EVERY_S) and self.child.poll() is None:
            if self._refused():
                return self._end(self._no())
            if self.relay and not self.relay.alive():
                return self._end("stopped: its relay to the API ended")
            by_relay = self.relay.usd if self.relay else 0.0
            try:
                # `ended_ts` now: no question to the store who came after it, so a server that is away blinds no look
                usd = cost(self.job, self.meta, jobtokens.measure(self.job, dict(self.job.meta, ended_ts=time.time())))
                usd = max(usd or 0.0, by_relay) if usd is not None or by_relay else None
                blind, none = 0, none + 1 if usd is None else 0
                if none >= NONE_LOOKS:
                    return self._end(lost)
                usd = usd or 0.0
                if usd >= min(told + NOTE_STEP, self.ceiling) and usd > told:
                    self.job.update(api_live_usd=round(usd, 6))
                    told = usd
            except Exception:  # noqa: BLE001 - a look that fails is counted, never the end of the guard
                blind += 1
                if blind >= BLIND_LOOKS:
                    return self._end(lost)
                usd = by_relay
            if usd >= self.ceiling:
                if self.relay:
                    self.relay.shut()           # the transcripts' measure may be the larger one
                return self._end(self.over)


def guard(job, cfg, child, relay=None):
    """The started guard of an API job, None for every other. The child's start is noted, for `end_orphans`."""
    if job.meta.get("billing") != API:
        return None
    g = Guard(job, cfg or config.load(), child, relay).start()
    job.update(child_start=jobs.proc_start(job.child_pid))
    return g


# --- when the runner dies, and its guard with it ----------------------------------------------------------------------
ORPHAN_DAYS = 3         # an orphan is looked for among the jobs of so many days: earlier ticks ended the older ones
ORPHAN_SOFT_S = 5       # from SIGINT to SIGKILL: a job start waits for it under the start lock
# Becomes the child (exec: same pid). A process of its own, no preexec_fn: the runner has threads. The signals go back to their
# defaults: Python ignores SIGPIPE, and a runner started in the background may have SIGINT ignored.
_BIND = ("import ctypes, os, signal, sys\n"
         "for s in (signal.SIGINT, signal.SIGPIPE, signal.SIGXFSZ): signal.signal(s, signal.SIG_DFL)\n"
         "ctypes.CDLL(None).prctl(1, int(signal.SIGINT), 0, 0, 0)\n"        # PR_SET_PDEATHSIG
         "if os.getppid() != int(sys.argv[1]): sys.exit(1)\n"               # the runner died before that call
         "os.execvp(sys.argv[2], sys.argv[2:])")


def bound(job, cmd, env):
    """An API job's command, so that the kernel sends the child SIGINT when its runner dies (Linux). A program that is not
    there stays as it is: `Popen` then names it. Call it in the runner's main thread: the signal goes by the thread."""
    if job.meta.get("billing") != API or not proctree._linux() or not shutil.which(cmd[0], path=env.get("PATH")):
        return cmd
    return [sys.executable, "-I", "-S", "-c", _BIND, str(os.getpid()), *cmd]


def recent():
    """`of_days` of the days an orphan is looked for in."""
    now = datetime.datetime.now()
    return of_days({(now - datetime.timedelta(days=i)).strftime("%Y%m%d") for i in range(ORPHAN_DAYS)})


def look():
    """`tick`, the step after a pause: `end_orphans`, and what a runner left to do at its job's ceiling. -> lines."""
    found = recent()
    return end_orphans(found) + (_gone_on(found) if tasks.on() else [])


def end_orphans(found=None):
    """Ends what works on for those of the API jobs `found` (`recent`) whose runner died: nobody keeps their ceiling. The child by its
    recorded pid and start, the rest by the job's kill tag; once per job (meta `api_orphan`). -> lines. No job's trouble raises.
    `lost` is also written, by the start of another job in its tree (store on); a job of another machine is that one's."""
    out = []
    for _, job, m in recent() if found is None else found:
        try:
            if not m.get("api_orphan") and m.get("status") in (*jobs.ACTIVE, "lost") and job.status(m) == "lost" \
                    and not (tasks.on() and jobs._store().elsewhere(m)):
                out += _end_orphan(job)
        except Exception as e:  # noqa: BLE001 - the next look tries again
            out.append(f"API job {job.id} lost its runner and could not be ended: {type(e).__name__}: {e}")
    return out


@store_freeze.whole                      # refused before the kill, not between it and the word on it
def _end_orphan(job):
    m, kid = job.meta, job.child_pid
    tag, start = m.get("kill_tag"), m.get("child_start")

    def find(table):
        got = jobkill.find(table, tag, {kid: start} if kid and start else {})
        return {p for p in got if jobs.pid_alive(p, fresh=True)}        # one that ended and waits to be reaped is through
    table = proctree.ps_table()
    if table is None:
        return []                               # could not look: the next one does
    was = find(table)
    if was:
        if kid in was and proctree._start(table[kid]) == start:
            proctree.signal_pid(kid, signal.SIGINT)
            jobs._wait_gone(kid, ORPHAN_SOFT_S)
        proctree.kill_found(find)
        table = proctree.ps_table()
        if table is None or find(table):
            return [f"API job {job.id} lost its runner: its processes could not all be ended, the next look tries again"]
    job.update(api_orphan=jobs.now_iso())
    if not was:
        return []
    line = f"ended API job {job.id}: its runner had died, so nothing kept its ceiling any more"
    jobkill.log(job, [line])
    return [line]


def finish(job, status, result, g):
    """(status, result) of an ended job: one its guard ended is `ended`, not failed or stopped."""
    if not isinstance(g, Guard) or not g.why or status not in ("stopped", "failed", "ended") \
            or job.stop_asked:
        return status, result
    return "ended", dict(result, status="ended", why=g.why, **({"api_refused": g.refused} if g.refused else {"api_ceiling": True}))


def go_on(job, result):
    """After a job's end is recorded: a task whose job reached its ceiling, or was refused by the API, is queued again, on the
    subscription. The choice is in task.json and decisions.md. Never raises: the task then waits for the orchestrator like any other.
    Store on: a runner may not write its task, so the next `look` does it."""
    m = job.meta
    if not (result.get("api_ceiling") or result.get("api_refused")) or not m.get("task") or tasks.on():
        return
    try:
        _queue_again(tasks.Task(config.tasks_dir() / m["task"]), job, result["why"], result.get("api_refused"))
    except Exception as e:  # noqa: BLE001
        print(f"{m['task']} not queued again after its API job: {type(e).__name__}: {e}")    # runner.log


def _gone_on(found):
    """`go_on` for the ended ones of `found`, once per job (meta `api_went_on`), by their person's round. -> lines"""
    from . import orch_person
    out = []
    for _, job, m in found:
        no = m.get("api_refused")
        if not (m.get("api_ceiling") or no) or m.get("api_went_on") or not m.get("task"):
            continue
        try:
            t = tasks.Task(config.tasks_dir() / m["task"])
            if not orch_person.mine(t):
                continue
            if _queue_again(t, job, (job.result or {}).get("why") or "stopped at its API ceiling", no):
                out.append(f"queued {t.id}: its API job {_ended_by(no)}, it goes on with the subscription")
            job.update(api_went_on=jobs.now_iso())
        except Exception as e:  # noqa: BLE001 - the next look tries again
            out.append(f"{m['task']} not queued again after its API job: {type(e).__name__}: {e}")
    return out


def _ended_by(refused):
    return f"was refused ({api_rest.SAID[refused]})" if refused else "reached its ceiling"


def _queue_again(t, job, why, refused=None):
    """-> True: `t` waits for a job on the subscription now. Not when it is over, queued, or went on after `job`."""
    took = []

    def change(d):
        del took[:]
        if d.get("status") in tasks.FINAL + ("queued",) or (d.get("jobs") or [None])[-1] != job.id:
            return
        d.update(billing=SUB, billing_why=api_rest.WHY[refused] if refused else CEILING, status="queued", queued=jobs.now_iso(),
                 queued_ts=time.time(), queued_reason=f"its API job {_ended_by(refused)}: goes on with the subscription", waiting_for=None)
        took.append(1)
    with tasks.together([t]):
        t.update(change)
        if took:
            t.log_decision("task billing", t.id, f"billing={SUB}", f"job {job.id} {why}")
    return bool(took)
