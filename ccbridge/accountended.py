# -*- coding: utf-8 -*-
"""A wait at an account's usage limit has a second shape: beacon does not wait for a reset that is hours away (a weekly limit), it ends the job with
the reason `usage_limit`. What such an ended job says of its Claude account; `accountlimit` counts it beside the jobs that stand and wait.

- **Evidence** (`_said`): the job's own record says `ended`, `usage_limit`, on the subscription, and the last event of its time in beacon's watch.jsonl is
  that `end`. What is not certain is no evidence.
- **How long it counts:** until the reset it names. No reset named, or one further away than `LONGEST_S` (no limit of a subscription is longer than a
  week): `UNNAMED_S` from the end on. A later proof that the account works ends it at once: `termlimit`'s (a good turn, a probe), or a job of
  any task that began on it after the end and worked to its own end, also when its answer waits for a check (`proven`).
- **Whose:** of a task, the last job on each account (`refused`): a task that went on elsewhere still tells of the account it left. Only a task's very last
  job makes the task one that waits there (`waits`).

It holds back no start (only a job that stands does that) and starts nothing. Reads files; asked only with a second account. Standard library only."""
import contextlib
import copy
import os
import sys
import time

from . import accounts, billing, digest

DAY = 86400.0
LONGEST_S = 8 * DAY          # a week, and a day for clocks and time zones
UNNAMED_S = DAY              # beacon gives up only on a reset that is more than 6 hours away or not known; a day later somebody may try again
WHY = "usage_limit"
WORKED = ("done", "needs_human")      # to its end; the second: its answer waits for a check. Not "ended": the limit itself ends so


def _began(meta):
    return meta.get("started_ts") or meta.get("created_ts")


def _on_account(meta):
    """Did the job use the subscription of a Claude account (not the API key, not this machine's model)?"""
    return meta.get("billing") not in (billing.API, billing.LOCAL)


def reset_of(evs, path, at):
    """{"until", "reset": beacon's text} of the end `evs[-1]` (of the time `at`), or None: no usable reset is named. The end names it, else the
    wait right before, else the session right before: beacon writes neither of the two for a reset that is more than 6 hours away."""
    def usable(x):
        return x is not None and at < x <= at + LONGEST_S
    for e in reversed(evs[-2:]):
        if e is evs[-1] or e.get("event") == "wait" and e.get("kind") == "rate_limit":
            until = digest.limit_until(e, path)
            if usable(until):
                return {"until": until, "reset": str(e.get("reset") or "")}
    got = evs[-2].get("result") if len(evs) > 1 and evs[-2].get("event") == "session" else None
    if isinstance(got, dict) and got.get("error_kind") == "rate_limit":
        until = got.get("reset_at")
        if type(until) in (int, float) and usable(until):
            return {"until": until, "reset": str(got.get("reset_text") or "")}
    return None


def end_time(end, path):
    """When the `end` event was written: its `ts`, else the file's time. OSError: not known."""
    return end["ts"] if type(end.get("ts")) in (int, float) else os.stat(path).st_mtime


def _said(meta, why, run, before, now):
    """(when it ended, the reset named or None) of a job that ended at the limit, else None. `before`: when the task's next job began."""
    began = _began(meta)
    if meta.get("status") != "ended" or why != WHY or meta.get("kind") != "beacon" or not _on_account(meta) or not run \
            or type(began) not in (int, float):
        return None
    path = os.path.join(run, "watch.jsonl")
    evs = [e for e in digest._jsonl_tail(path, 400) if isinstance(e, dict) and e.get("event") in ("session", "wait", "end")]
    if before is not None:                                      # one run has the events of all jobs of its task
        evs = [e for e in evs if type(e.get("ts")) in (int, float) and e["ts"] < before]
    if not evs or evs[-1]["event"] != "end" or evs[-1].get("why") != WHY:
        return None
    try:
        at = end_time(evs[-1], path)
    except OSError:
        return None
    if not began <= at <= now + 60:
        return None
    got = reset_of(evs, path, at)
    return at, got["until"] if got else None


def over(meta, why, run, now, doc, before=None):
    """{"until": the reset or None: not named} while this job's end says that its account is at its limit, else None. `doc`: `termlimit.read()`, or `proven`."""
    from . import termlimit
    got = _said(meta, why, run, before, now)
    if not got or now >= (got[1] or got[0] + UNNAMED_S) or got[0] < termlimit.of(doc, accounts.owner(meta)).get("back", 0) <= now:
        return None
    return {"until": got[1]}


def last(t, meta, now=None, doc=None):
    """`over` of the last job of the task `t`, None also when the task does not wait for its orchestrator (running, queued, finished, held)."""
    from . import termlimit
    j = t.last_job
    if t.data.get("mode") == "plan" or t.status() != "needs_orchestrator" or meta.get("status") != "ended":
        return None
    return over(meta, (j.result or {}).get("why"), t.data.get("beacon_run"), time.time() if now is None else now, termlimit.read() if doc is None else doc)


def _read(rows, now):
    """`rows`, as `refused` takes them, as far back as they can tell something."""
    out = []
    for meta, result in rows:
        if not isinstance(meta, dict) or type(_began(meta)) not in (int, float):
            break                                               # whose job it was is not known: the ones before may be out of date
        out.append((meta, result))
        if type(meta.get("ended_ts")) in (int, float) and meta["ended_ts"] < now - LONGEST_S:
            break
    return out


def refused(rows, run, now, doc):
    """{account id: `over`} of a task. `rows`: (meta, a function that gives its result) of its jobs, the newest first."""
    out, seen, before = {}, set(), None
    for meta, result in rows:
        acc = accounts.owner(meta)
        if _on_account(meta) and acc not in seen:
            seen.add(acc)
            if meta.get("status") == "ended":
                got = result()
                if lim := over(meta, got.get("why") if isinstance(got, dict) else None, run, now, doc, before):
                    out[acc] = lim
        before = _began(meta)
    return out


def proven(doc, read, now):
    """A copy of `doc` (`termlimit.read()`) in which a job that worked to its end (`WORKED`) is a proof like a pane's good turn: usage was there when it began.
    `read`: `read_tasks`."""
    from . import termlimit
    out = copy.deepcopy(doc)
    for rows, _run in read:
        for meta, _result in rows:
            acc = accounts.owner(meta)
            if meta.get("status") in WORKED and meta.get("kind") == "beacon" and _on_account(meta) \
                    and termlimit.of(out, acc).get("back", 0) < _began(meta) <= now:
                termlimit._put(out, acc, "back", _began(meta))
    return out


def recent(d, now):
    """May this task's jobs still tell something? One that is finished: only when that was not long ago (no job is read for the others)."""
    from . import tasks, webparts
    return d.get("mode") != "plan" and (d.get("status") not in tasks.FINAL or (webparts.parse_ts(d.get("updated")) or 0) > now - LONGEST_S)


def read_tasks(every, now):
    """[(`_read`, beacon's run)] of these tasks."""
    return [(_read(((j.meta, lambda j=j: j.result) for j in reversed(t.jobs)), now), t.data.get("beacon_run")) for t in every if recent(t.data, now)]


def of_tasks(every, now, doc):
    """(`proven`, {account id: until or None}) from the jobs of these tasks."""
    return _of(read_tasks(every, now), now, doc)


def _of(read, now, doc):
    doc = proven(doc, read, now)
    return doc, merged(refused(rows, run, now, doc) for rows, run in read)


def of_facts(facts, person, doc):
    """The same from what a page of the board has read."""
    from . import boardrows, orch_ident
    read = []
    for run in facts.doc["runs"]:
        d = facts.data.get(run["id"], {})
        ids = [i for i in d.get("jobs") or () if isinstance(i, str)]
        if ids and d.get("beacon_run") and recent(d, facts.now) and orch_ident.person_of(facts.governs(run)) == person:
            read.append((_read(((boardrows.meta(i), lambda i=i: boardrows.result(i)) for i in reversed(ids)), facts.now), d["beacon_run"]))
    return _of(read, facts.now, doc)


def merged(found):
    out = {}
    for got in found:
        for acc, lim in got.items():
            out[acc] = max(out.get(acc) or 0, lim["until"] or 0) or None
    return out


def on_now(repo, meta, lim):
    """`lim` (`digest.usage_limit(ended=True)`) for the board's words, with `now_on`: the account the repository uses now, when that is another one."""
    try:
        if not lim or meta.get("billing") == billing.API or not repo or not accounts.several():
            return lim
        name = accounts.for_repo(repo)
        return lim if accounts.ident(name) == accounts.owner(meta) else dict(lim, now_on=name)
    except accounts.AccountError:
        return lim


def clock(until, now):
    """A reset on the wall clock, with its date when that is not today."""
    day = [time.strftime("%Y-%m-%d", time.localtime(x)) for x in (until, now)]
    return digest._hm(until) if day[0] == day[1] else time.strftime("%d %b %H:%M", time.localtime(until))


@contextlib.contextmanager
def claimed(t, j):
    """Take the end of this job for one process and thread while its task is continued, on the task itself: a second press and `task continue` find it
    taken. -> did it? Afterwards the mark is as it was: one that stays would keep the automatic round off this job's end."""
    from . import orch_trigger
    key, was = orch_trigger.CLAIM, []

    def take(d):
        cur = d.get(key)
        # a manual claim (`task continue` at work) holds as long as an automatic one, not longer: a server outlives a continue that was refused
        if not (isinstance(cur, dict) and cur.get("job") == j.id and orch_trigger.in_flight(dict(cur, manual=False))):
            was.append(cur)
            d[key] = {"job": j.id, "pid": os.getpid(), "ts": time.time()}

    def give(d):
        cur = d.get(key)
        if isinstance(cur, dict) and cur.get("job") == j.id and cur.get("pid") == os.getpid():
            d[key] = was[0]
            if was[0] is None:
                del d[key]
    t.update(take)
    try:
        yield bool(was)
    finally:
        if was:
            try:
                t.update(give)
            except Exception as e:  # noqa: BLE001 - the store is away: the mark ends with this process, or by its age
                print(f"accountended: {t.id}: {type(e).__name__}", file=sys.stderr)
