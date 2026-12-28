# -*- coding: utf-8 -*-
"""Usage sums for the run board (`webusage` reads the session files): a run's and a repo's tokens over the windows
(all, 7 d, 24 h, 1 h, the burn window, the 7 days before it), and which message ids the interactive conversations of a
repo count for. All of it kept between builds and made again only where a session changed or a message left a window.

A window's content changes with the time only when a message's time passes one of its edges: `spans` gives a series'
share of each window together with the clock interval in which that share holds (shortened by `EDGE` at both ends, far
above what the float arithmetic can be off). Outside it, the share is made again."""
import bisect
from itertools import islice

KEYS = ("input", "cache_write", "cache_read", "output")
HOUR, DAY = 3600.0, 86400.0
EDGE = 0.001                # seconds
EVER = float("inf")


def compact(n):
    """1.4B / 404M / 8.2k / 950: one decimal under 10, none above."""
    n = float(n or 0)
    units = ((1e9, "B"), (1e6, "M"), (1e3, "k"))
    for i, (div, suf) in enumerate(units):
        if abs(n) >= div:
            v = n / div
            t = f"{v:.1f}"
            if abs(float(t)) >= 10:
                t = f"{v:.0f}"
            if abs(float(t)) >= 1000 and i:              # 999.96k reads 1.0M, like the page's fmtTokens
                return compact(units[i - 1][0])
            return t + suf
    return "1.0k" if round(abs(n)) >= 1000 else f"{n:.0f}"


def empty():
    return {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "total": 0, "usd": 0.0, "sessions": 0}


def add(acc, c, usd, sessions=1):
    for k, v in zip(KEYS, c):
        acc[k] += v
    acc["total"] += sum(c)
    acc["usd"] = round(acc["usd"] + usd, 4)
    acc["sessions"] += sessions


def merge(acc, other):
    add(acc, [other[k] for k in KEYS], other["usd"], other["sessions"])


def spans(series, now, hours):
    """([(window, counters, usd)] of one session that has something in it, from, until): what it adds to its repo, the
    same for every `now` in from <= now < until. Windows: all, d7, h24, h1, burn, before."""
    out, end = [("all", series.own, series.usd)], now - hours * HOUR
    for name, lo, hi in (("d7", now - 7 * DAY, None), ("h24", now - DAY, None), ("h1", now - HOUR, None),
                         ("burn", end, None), ("before", end - 7 * DAY, end)):
        w = series.window(lo, hi)
        if w:
            out.append((name, *w))
    since, until, times = -EVER, EVER, series.times
    for age in (7 * DAY, DAY, HOUR, hours * HOUR, hours * HOUR + 7 * DAY):
        i = bisect.bisect_right(times, now - age)
        if i:
            since = max(since, times[i - 1] + age + EDGE)
        if i < len(times):
            until = min(until, times[i] + age - EDGE)
    return out, since, until


def resumed(files, lock):
    """`files` (a run's `webusage._Sess`, oldest first), each with `prior` set to the largest running total (counters,
    usd) its session's earlier files there reached (`--resume` restores `modelUsage` and `total_cost_usd`), re-snapshot
    when that changed."""
    top = {}
    for s in files:
        p = top.get(s.sid) if s.sid else None
        if p != s.prior:
            with lock:
                s.prior = p
                s.snapshot()
        if s.sid and s.result is not None and (p is None or (s.usd, sum(s.result)) > (p[1], sum(p[0]))):
            top[s.sid] = (s.result, s.usd, s.models)
    return files


def less(result, usd, prior):
    """(`result` counters, `usd`) less the `prior` (counters, usd) running total, never below 0; as given without one."""
    if result is None or prior is None:
        return result, usd
    return tuple(max(0, a - b) for a, b in zip(result, prior[0])), max(0.0, usd - prior[1])


class Run:
    """One run's usage: `tokens`, and what its sessions add to its repo, from `since` until `until`."""
    __slots__ = ("series", "hours", "tokens", "adds", "since", "until")

    def __init__(self, series, now, hours):
        self.series, self.hours, self.tokens = series, hours, empty()
        self.adds, self.since, self.until = [], -EVER, EVER
        for s in series:
            add(self.tokens, s.own, s.usd)
            got, since, until = spans(s, now, hours)
            self.adds.append(got)
            self.since, self.until = max(self.since, since), min(self.until, until)

    def holds(self, series, now, hours):
        return hours == self.hours and self.since <= now < self.until and len(series) == len(self.series) \
            and all(a is b for a, b in zip(series, self.series))


class Repo:
    """One project's sums: its runs' (`parts`: [(Run, does it count for alerts)]), then its interactive conversations'
    (`panes`: a Run)."""

    def __init__(self, parts=(), panes=None):
        self.parts, self.pane_part = parts, panes
        self.all, self.d7, self.h24, self.h1 = empty(), empty(), empty(), empty()
        self.panes, self.panes_7d = empty(), empty()
        self.burn = self.before = 0             # tokens in the burn window / in the 7 days before it
        self.a7 = empty()                       # d7 without the token audits' own runs: what the alerts see
        sums = {"all": (self.all,), "d7": (self.d7, self.a7), "h24": (self.h24,), "h1": (self.h1,)}
        audit = dict(sums, d7=(self.d7,))       # a token audit's own run: never its repo's burn (no self-trigger)
        pane = dict(sums, all=(self.all, self.panes), d7=(self.d7, self.a7, self.panes_7d))
        for run, alert in parts:
            self._fold(run, sums if alert else audit, alert)
        if panes is not None:
            self._fold(panes, pane, True)

    def _fold(self, run, sums, alert):
        for adds in run.adds:
            for name, c, usd in adds:
                if name == "burn":
                    self.burn += sum(c) if alert else 0
                elif name == "before":
                    self.before += sum(c) if alert else 0
                else:
                    for acc in sums[name]:
                        add(acc, c, usd)

    def holds(self, parts, panes):
        return panes is self.pane_part and len(parts) == len(self.parts) and all(
            a is c and b == d for (a, b), (c, d) in zip(parts, self.parts))


class Claims:
    """Which message ids the interactive conversations of one project count for. An id counts once: for the first
    conversation that has it (by session id), and for none when one of the repo's run sessions has it.

    A session's messages only ever grow (`webusage._Sess`; a file read anew is a new object), so a build takes just the
    ids that came since the last one. Anything that takes an id away from a conversation (a session gone or read anew,
    an id that a run or an earlier conversation has, too) starts over."""

    def __init__(self, make):
        self.make = make                        # [(counters, time)] -> a series
        self._start()

    def _start(self):
        self.taken, self.ran, self.owner = {}, set(), {}      # id(session) -> [session, ids taken, its conversation]
        self.kept, self.out = {}, []                          # conversation -> (its files' series, its own series)

    def series(self, ran, convs):
        """[series] of `convs` [(conversation, [sessions])], sorted; the same list while nothing changed. `ran`: the repo's run sessions."""
        if not self._take(ran, convs):
            self._start()
            self._take(ran, convs)              # in order, from nothing: never refused
        kept, out = {}, []
        for conv, files in convs:
            key = [s.series for s in files]
            got = self.kept.get(conv)
            if got is None or len(got[0]) != len(key) or any(a is not b for a, b in zip(got[0], key)):
                msgs = {}
                for s in files:
                    msgs.update((k, v) for k, v in s.msgs.items() if self.owner.get(k) == conv)
                got = (key, self.make(msgs.values()) if msgs else None)
            kept[conv] = got
            if got[1] is not None:
                out.append(got[1])
        self.kept = kept
        if len(out) != len(self.out) or any(a is not b for a, b in zip(out, self.out)):
            self.out = out
        return self.out

    def _take(self, ran, convs):
        """Takes the new ids in; False: start over."""
        now = {id(s): (s, None) for s in ran}
        now.update((id(s), (s, conv)) for conv, files in convs for s in files)
        if any(k not in now or now[k][1] != conv for k, (_, _, conv) in self.taken.items()):
            return False
        for k, (s, conv) in now.items():
            t = self.taken.setdefault(k, [s, 0, conv])
            if len(s.msgs) == t[1]:
                continue
            fresh = list(islice(s.msgs, t[1], None))
            t[1] = len(s.msgs)
            if conv is None:
                if not self.owner.keys().isdisjoint(fresh):
                    return False
                self.ran.update(fresh)
                continue
            for mid in fresh:
                if mid not in self.ran and self.owner.setdefault(mid, conv) > conv:
                    return False
        return True
