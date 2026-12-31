# -*- coding: utf-8 -*-
"""Tokens and list price per person by repository, model and day, for the People page (`people_page`). `usage_people` says whose each session is and
which count (`usage_people.people`, its `into`); `usage_split` says what of a session was which model's. Nothing is counted here a second time.

A window is the last N times 24 h; its days are this machine's calendar days, so the first one is a part of a day. A job without a task (`ccbridge run`)
has its whole usage at its end and no model on record. Names go in the order of the alphabet, days in theirs: never by tokens or price."""
import datetime
import os

from . import boardrows, config, usage_people, usage_split, webparts, webusage

DAY = 86400.0
HOUR = 3600.0


class Into:
    """What `usage_people.people` hands over as it folds: whose each part is, and the jobs without a task."""

    def __init__(self):
        self.parts, self.bare = [], []          # [(person, repository id, its name, [sessions])], [(person, repository id, its name, end, usage)]


def gather(now, days, home, reads=webusage.annotate):
    """(`Into`, the tasks' records, runs root) of the last `days` days, for whom this thread reads."""
    from .webruns import RUNS_MAX
    root, reals = os.path.normpath(config.expand(config.load()["beacon_runs"])), webparts.Reals()
    recs, into = webparts.records(root, reals), Into()
    shown = [dict(t, repo=reals[t["run"]["repo"]]) for t in webparts.newest(recs, reals)[:RUNS_MAX]]
    runs = [{"id": t["run"]["id"], "project": t["run"]["project"], "repo": t["repo"], "status": None} for t in shown]
    usage = reads(root, runs, [], now, reals)
    usage_people.people(root, recs, shown, usage["other_repos"], home, now, (("tokens", days * DAY),), into)
    return into, recs, root


def day_windows(now, days):
    """[(YYYY-MM-DD, lo, hi)] of the calendar days that the window touches, the oldest first; hi of the last one is `now`."""
    lo, out = now - days * DAY, []
    d = datetime.datetime.fromtimestamp(lo).date()
    while True:
        end = datetime.datetime.combine(d + datetime.timedelta(days=1), datetime.time()).timestamp()
        out.append((d.isoformat(), lo, min(end, now)))
        if end >= now:
            return out
        lo, d = end, d + datetime.timedelta(days=1)


def _empty():
    return {"tokens": 0, "input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "usd": 0.0, "unpriced": 0}


def _add(row, c, usd):
    for k, n in zip(("input", "cache_write", "cache_read", "output"), c):
        row[k] += n
    row["tokens"] += sum(c)
    if usd is None:
        row["unpriced"] += sum(c)               # tokens whose price nobody knows: said beside the price, never counted as 0
    else:
        row["usd"] += usd


def _done(row, **more):
    return {**more, **row, "usd": None if row["unpriced"] and row["unpriced"] == row["tokens"] else round(row["usd"], 4)}


class _Person:
    def __init__(self):
        self.all, self.repos, self.models, self.days = _empty(), {}, {}, {}

    def add(self, rid, name, model, day, c, usd):
        for row in (self.all, self.repos.setdefault((name, rid), _empty()), self.models.setdefault(model, _empty()), self.days.setdefault(day, _empty())):
            _add(row, c, usd)

    def doc(self, windows):
        return {"total": _done(self.all),
                "repos": [_done(r, name=n, repo="" if i.startswith("?") else i) for (n, i), r in sorted(self.repos.items())],
                "models": [_done(r, model=m or "not recorded") for m, r in sorted(self.models.items())],
                "days": [_done(self.days.get(d) or _empty(), day=d) for d, _, _ in windows]}


def parts(into, now, days):
    """(person, repository id, its name, model, day, counters, usd or None) of what `gather` handed over, one for each session, model and day."""
    windows = day_windows(now, days)
    for pid, rid, name, sessions in into.parts:
        for s in sessions:
            if not s.times or s.times[-1] <= windows[0][1]:
                continue
            for m in s.split.models():
                t = m.series.times
                for day, lo, hi in windows:
                    if t and t[0] <= hi and t[-1] > lo and (got := m.window(lo, hi)):
                        yield (pid, rid, name, m.model, day, *got)
    for pid, rid, name, end, u in into.bare:
        day = next((d for d, lo, hi in windows if lo < end <= hi), None)
        if day:
            yield pid, rid, name, usage_split.NOT_NAMED, day, [u[k] for k in ("input", "cache_write", "cache_read", "output")], u["usd"]


def tokens(into, now, days):
    """{person: {"total", "repos", "models", "days"}} of what `gather` handed over."""
    out = {}
    for pid, *part in parts(into, now, days):
        out.setdefault(pid, _Person()).add(*part)
    return {pid: p.doc(day_windows(now, days)) for pid, p in out.items()}


def reported(rows, at, days):
    """One person's part of `tokens`, from the rows that their own program counted at `at` (`people_sums`)."""
    p = _Person()
    for day, rid, name, model, *c, usd in rows:
        p.add(rid, name, model, day, c, usd)
    return p.doc(day_windows(at, days))


def hours(into, now, days):
    """{person: {n: tokens}} of the hours before `now` (0: the last one), those without any left out: the base of the alert (`people_alerts`)."""
    out = {}
    for pid, _, _, sessions in into.parts:
        for s in sessions:
            mine = out.setdefault(pid, {})
            for n in {int((now - t) // HOUR) for t in s.times if now - days * DAY < t <= now}:
                if got := s.window(now - (n + 1) * HOUR, now - n * HOUR):
                    mine[n] = mine.get(n, 0) + sum(got[0])
    for pid, _, _, end, u in into.bare:
        if now - days * DAY < end <= now:
            n = int((now - end) // HOUR)
            out.setdefault(pid, {})[n] = out.get(pid, {}).get(n, 0) + u["total"]
    return out


def jobs_of(home, whose, now, days):
    """{person: {"ran", "failed", "running", "waiting"}}: the jobs that ended in the window and those of now. A job's person: its row's, without the
    store its task's (`whose`: {task: person}), else this home's. None of a repository that somebody else keeps private from the reader."""
    from . import jobs, tasks
    lo, out = now - days * DAY, {}
    if tasks.on():
        rows = jobs._store().seen_since(lambda i: jobs.Job(config.jobs_dir() / i), lo)
    else:
        ids, rows = boardrows.job_ids(), []
        read = boardrows.meta_reader(ids, str(config.jobs_dir()))
        for i in ids:
            m = read(i)
            if m:
                rows.append((jobs.Job(config.jobs_dir() / i), m, whose.get(m.get("task")) or home))
    for j, m, pid in rows:
        n = out.setdefault(pid, {"ran": 0, "failed": 0, "running": 0, "waiting": 0})
        end = webparts.ts_of(m.get("ended_ts"))
        st = m.get("status")
        if st == "queued":
            n["waiting"] += 1
        elif st in jobs.ACTIVE:
            alive = j.status(m) in jobs.ACTIVE
            n["running"] += alive
            began = webparts.ts_of(m.get("created_ts"))
            if not alive and began is not None and began > lo:          # its runner died without a word: it ended, nobody knows when
                n["ran"], n["failed"] = n["ran"] + 1, n["failed"] + 1
        elif end is not None and lo < end <= now:
            n["ran"] += 1
            n["failed"] += st not in ("done", "stopped")
    return out
