# -*- coding: utf-8 -*-
"""Token usage for the run board (`runs.json`): per session, run, repo, and the cache / burn alerts.

Every beacon run dir `<beacon_runs>/<run>/sessions/*.jsonl` holds one Claude Code session's stream-json per file.
A session's usage is its final `{"type":"result"}` event's `usage` (+ `total_cost_usd`); a session without one
(killed) sums its assistant messages' `message.usage`, each `message.id` once (the last event per id wins).
Four counters: input, cache_write, cache_read, output; total = their sum.

Windows (1 h, 24 h, 7 d, the burn window) use each message's own `timestamp` (UTC ISO 8601), a message without one
the time in the session's file name (`YYYYMMDD-HHMMSS-...`, local time), never the file's mtime. A session with a
`result` shares each of its counters over time in proportion to its messages' same counter, so a window holding the
whole session equals the session's total. Output is shared by the messages' input + cache instead (an assistant
event's `output_tokens` is a stream-start value, far below the real one), as is a counter no message carries; by
message count when no message has input or cache. With no messages the result counts at the file-name time.

Interactive Claude Code sessions are added to their repo (API fields `panes`, `panes_7d`): every transcript of the
repo path's Claude Code project folder (`termctx.project_dir`) whose `entrypoint`, read from its first lines, is `cli`
(New conversation, `/clear`, a session started by hand), and the Terminal tab's pane ids (`termctx.pane_sessions`)
wherever their transcript is. Headless sessions (`sdk-cli`: the workers, counted from the run dirs) are never counted.
A `message.id` repeated across a repo's conversations counts once; their time is each line's `timestamp`, usd 0.

Each file is parsed once per (inode, size, mtime_ns); a file that only grew is read on from where the last read
stopped (at a line boundary), so a poll reads just the new lines; a shrunk or replaced file is read again. The first
read of an interactive transcript above `PANE_TAIL` starts that far from its end. Unreadable / malformed lines are
skipped, never fatal. `annotate` adds `tokens` to each run, `tokens` / `tokens_7d` / `tokens_24h` / `tokens_1h` /
`panes` / `panes_7d` / `alerts` to each repo and returns the top-level `usage`."""
import bisect
import datetime
import json
import os
import re
import threading

from . import config, termalias, termctx, tokaudit_state

KEYS = ("input", "cache_write", "cache_read", "output")
SRC = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
       "cache_read": "cache_read_input_tokens", "output": "output_tokens"}
NAME_TS = re.compile(r"(\d{8}-\d{6})")
CTX_TURNS = 20
HOUR, DAY = 3600.0, 86400.0
READ_CHUNK = 1 << 20
LINE_MAX = termctx.LINE_MAX
PANE_TAIL = 64 * 1024 * 1024
ZERO = (0, 0, 0, 0)
_cache = {}                 # path -> _Sess (run session files)
_panes = {}                 # path -> _Sess (interactive transcripts)
_series = {}                # project -> (signature, [_Series]) of its interactive conversations (all their files)
_lock = threading.Lock()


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


def _counters(u):
    out = []
    for k in KEYS:
        v = u.get(SRC[k]) if isinstance(u, dict) else None
        out.append(int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0)
    return tuple(out)


class _Series:
    """An immutable snapshot of one session's usage over time: times (sorted) and running sums of the messages'
    counters, plus the session's own counters (`result`'s, else the sums)."""
    __slots__ = ("times", "sums", "own", "usd", "every", "count", "shared")

    def __init__(self, msgs, result=None, usd=0.0, fallback=None):
        raw = [(ts if ts is not None else fallback, c) for c, ts in msgs]
        if result is not None and not any(sum(c) for _, c in raw):
            raw = [(fallback, result)]          # nothing to share the result over: all of it at the session's time
        timed = sorted((x for x in raw if x[0] is not None), key=lambda x: x[0])
        self.times = tuple(x[0] for x in timed)
        sums, acc = [ZERO], ZERO
        for _, c in timed:
            acc = tuple(p + q for p, q in zip(acc, c))
            sums.append(acc)
        self.sums = tuple(sums)
        every = tuple(sum(c[i] for _, c in raw) for i in range(4))
        self.every, self.count = every, len(raw)    # a share's denominators: messages with and without a time
        self.shared = result is not None
        self.own = result if self.shared else every
        self.usd = usd

    def window(self, lo, hi=None):
        """(counters, usd) spent in lo < time <= hi (hi None: no upper bound), or None when no message is in it."""
        i = bisect.bisect_right(self.times, lo)
        j = len(self.times) if hi is None else bisect.bisect_right(self.times, hi)
        if j <= i:
            return None
        part = tuple(q - p for p, q in zip(self.sums[i], self.sums[j]))
        c = self._share(part, j - i) if self.shared else part
        total = sum(self.own)
        return c, self.usd * sum(c) / total if total else 0.0

    def _share(self, part, msgs):
        """The `result` counters' share of a window holding `msgs` messages that sum to `part`."""
        every, own = self.every, self.own
        n, d = sum(part[:3]), sum(every[:3])             # the input + cache weight (not output: see the module text)
        if not d:
            n, d = msgs, self.count
        return tuple(own[k] * part[k] // every[k] if k < 3 and every[k] else own[k] * n // d for k in range(4))


class _Sess:
    """One session file's running parse state."""
    __slots__ = ("size", "mtime", "ino", "offset", "skip", "msgs", "result", "usd", "ctx", "ts", "series")

    def __init__(self, ts, offset=0):
        self.size = self.mtime = self.ino = 0
        self.offset, self.skip = offset, offset > 0          # a read starting mid-file drops its first partial line
        self.msgs, self.result, self.usd, self.ctx, self.ts = {}, None, 0.0, [], ts
        self.series = _Series(())

    def feed(self, line):
        if b'"usage"' not in line or len(line) > LINE_MAX:
            return
        try:
            e = json.loads(line)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return
        if not isinstance(e, dict):
            return
        if e.get("type") == "result" and isinstance(e.get("usage"), dict):
            self.result = _counters(e["usage"])
            c = e.get("total_cost_usd")
            self.usd = float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) and c >= 0 else 0.0
        elif e.get("type") == "assistant" and isinstance(e.get("message"), dict):
            m = e["message"]
            mid = m.get("id")
            if not isinstance(m.get("usage"), dict) or not isinstance(mid, str):
                return
            c = _counters(m["usage"])
            if mid not in self.msgs:
                self.ctx.append(None)
            t = termctx.parse_ts(e.get("timestamp"))
            self.msgs[mid] = (c, t.timestamp() if t else None)
            self.ctx[-1] = c[0] + c[1] + c[2]
            del self.ctx[:-CTX_TURNS]

    def snapshot(self):
        self.series = _Series(self.msgs.values(), self.result, self.usd, self.ts)

    def counters(self):
        return self.series.own

    def context(self):
        vals = [v for v in self.ctx if v is not None]
        return sum(vals) / len(vals) if vals else 0.0


def _name_ts(name):
    m = NAME_TS.match(name)
    if not m:
        return None
    try:
        return datetime.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").timestamp()
    except (ValueError, OverflowError):
        return None


def session(path, cache=None, tail_max=None):
    """The parse state of one session file, read only as far as it changed since the last call."""
    cache = _cache if cache is None else cache
    try:
        st = os.stat(path)
    except OSError:
        return None
    with _lock:
        s = cache.get(path)
        if s is not None and (s.size, s.mtime, s.ino) == (st.st_size, st.st_mtime_ns, st.st_ino):
            return s
        if s is None or st.st_size < s.offset or st.st_ino != s.ino:
            start = max(0, st.st_size - tail_max) if tail_max else 0
            s = _Sess(_name_ts(os.path.basename(path)), start)
        try:
            with open(path, "rb") as f:
                f.seek(s.offset)
                tail = b""
                while True:
                    buf = f.read(READ_CHUNK)
                    if not buf:
                        break
                    lines = (tail + buf).split(b"\n")
                    tail = lines.pop()
                    for line in lines:
                        if s.skip:
                            s.skip = False
                        else:
                            s.feed(line)
                        s.offset += len(line) + 1
                if not s.skip and tail.rstrip().endswith(b"}"):   # a last line without its newline yet: counted now,
                    s.feed(tail)                                  # read again once it grows (feeding twice: no-op)
        except OSError:
            return cache.get(path)
        s.size, s.mtime, s.ino = st.st_size, st.st_mtime_ns, st.st_ino
        s.snapshot()
        cache[path] = s
        return s


def interactive_series(project, convs, seen, ran=()):
    """[_Series], one per conversation of `convs` [(session id, transcript)] over its transcript and its subagents'
    files; a `message.id` counts once across all of them (a forked or resumed conversation repeats its history) and
    not at all when one of the repo's run sessions `ran` [(path, _Sess)] has it (a worker's history, forked)."""
    loaded = []
    for _, first in sorted(convs):
        files = []
        for path in map(str, termctx.with_subagents(first)):
            s = session(path, _panes, PANE_TAIL)
            if s is not None:
                seen.add(path)
                files.append((path, s))
        loaded.append(files)
    with _lock:
        sig = tuple(tuple((p, s.size, s.mtime, s.ino) for p, s in files) for files in (ran, *loaded))
        got = _series.get(project)
        if got is None or got[0] != sig:
            claimed, out = set().union(*(s.msgs for _, s in ran)), []
            for files in loaded:
                msgs = {}
                for _, s in files:
                    msgs.update((k, v) for k, v in s.msgs.items() if k not in claimed)
                claimed.update(msgs)
                if msgs:
                    out.append(_Series(msgs.values()))
            got = _series[project] = (sig, out)
        return got[1]


def run_sessions(root, rid):
    """[(file name, _Sess)] of one run dir, oldest first."""
    d = os.path.join(root, rid, "sessions")
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".jsonl"))
    except OSError:
        return []
    out = []
    for n in names:
        s = session(os.path.join(d, n))
        if s is not None:
            out.append((n, s))
    return out


def _empty():
    return {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "total": 0, "usd": 0.0, "sessions": 0}


def _add(acc, c, usd, sessions=1):
    for k, v in zip(KEYS, c):
        acc[k] += v
    acc["total"] += sum(c)
    acc["usd"] = round(acc["usd"] + usd, 4)
    acc["sessions"] += sessions


def _merge(acc, other):
    _add(acc, [other[k] for k in KEYS], other["usd"], other["sessions"])


class _Repo:
    """One project's sums while `annotate` runs."""

    def __init__(self):
        self.all, self.d7, self.h24, self.h1 = _empty(), _empty(), _empty(), _empty()
        self.panes, self.panes_7d = _empty(), _empty()
        self.burn = self.before = 0             # tokens in the burn window / in the 7 days before it
        self.a7 = _empty()                      # d7 without the token audits' own runs: what the alerts see
        self.ctx = 0.0                          # largest context per turn of a running job

    def add(self, series, now, hours, pane=False, alert=True):
        _add(self.all, series.own, series.usd)
        if pane:
            _add(self.panes, series.own, series.usd)
        windows = [(self.d7, 7 * DAY), (self.h24, DAY), (self.h1, HOUR)] + ([(self.panes_7d, 7 * DAY)] if pane else []) \
            + ([(self.a7, 7 * DAY)] if alert else [])
        for acc, span in windows:
            w = series.window(now - span)
            if w:
                _add(acc, *w)
        if not alert:                           # a token audit's own run: never its repo's burn (no self-trigger)
            return
        end = now - hours * HOUR
        w = series.window(end)
        self.burn += sum(w[0]) if w else 0
        w = series.window(end - 7 * DAY, end)
        self.before += sum(w[0]) if w else 0


def _thresholds():
    d = config.DEFAULTS
    try:
        cfg = config.load()
    except (SystemExit, Exception):      # noqa: BLE001 - a broken config.json must not break the board
        cfg = d
    out = {}
    for k in config.USAGE_KEYS:
        try:
            out[k] = float(cfg.get(k, d[k]))
        except (TypeError, ValueError):
            out[k] = float(d[k])
    return out


def alerts_of(t7, burn, before, ctx, th):
    """The repo's alerts: its tokens of 7 d, tokens in the last `usage_burn_hours`, tokens in the 7 days before that
    window, its running jobs' context per turn (largest), thresholds."""
    out = []
    seen = t7["input"] + t7["cache_write"] + t7["cache_read"]
    if t7["total"] >= th["usage_min_tokens"] and seen:
        hit, wshare = t7["cache_read"] / seen, t7["cache_write"] / seen
        if hit < th["usage_cache_hit_min"]:
            out.append({"kind": "cache", "level": "warn", "value": round(hit, 3),
                        "text": f"cache hit {hit * 100:.0f}% (7 d), below {th['usage_cache_hit_min'] * 100:.0f}%"})
        elif wshare > th["usage_cache_write_max"]:
            out.append({"kind": "cache", "level": "warn", "value": round(wshare, 3),
                        "text": f"cache writes {wshare * 100:.0f}% of input (7 d), above "
                                f"{th['usage_cache_write_max'] * 100:.0f}%"})
    hours = th["usage_burn_hours"]
    usual = before * hours / (7 * 24.0)          # the same length's average over those 7 days
    if burn > 0 and burn >= th["usage_burn_min"] and burn >= th["usage_burn_factor"] * usual:
        why = f"{burn / usual:.1f}x its usual" if usual else "nothing the 7 days before"
        out.append({"kind": "burn", "level": "warn", "value": burn,
                    "text": f"{compact(burn)} tokens in {hours:g} h, {why}"})
    if ctx > th["usage_ctx_max"]:
        out.append({"kind": "burn", "level": "warn", "value": int(ctx), "text": f"job context {compact(ctx)} per turn"})
    return out


def _interactive(where):
    """{project: [(session id, transcript)]} of the interactive conversations of `where`'s repo paths, each once; one
    still under a renamed repo's old path is that repo's (`termalias`)."""
    found, renames = {}, termalias.renames()     # session id -> (project, transcript)
    where = termalias.with_old_paths(where, renames)
    for path in where:
        try:
            for f in sorted(termctx.project_dir(path).glob("*.jsonl")):
                project = termalias.project_of(path, f, where, renames) if termctx.entrypoint(str(f)) == "cli" else None
                if project:
                    found.setdefault(f.stem, (project, f))
        except Exception:                # noqa: BLE001 - an unreadable folder or launcher must not break the board
            continue
    try:
        for path, sid in termctx.pane_sessions():
            if where.get(path) and sid not in found:
                f = termctx.locate(path, sid)
                if f is not None and termctx.entrypoint(str(f)) != "sdk-cli":
                    found[sid] = (where[path], f)
    except Exception:                    # noqa: BLE001 - same
        pass
    out = {}
    for sid, (project, f) in found.items():
        out.setdefault(project, []).append((sid, f))
    return out


def _add_interactive(per, where, ran, now, hours):
    """Each project's interactive conversations into its sums."""
    seen, convs = set(), _interactive(where)
    for project, found in convs.items():
        try:
            for series in interactive_series(project, found, seen, ran.get(project, ())):
                per.setdefault(project, _Repo()).add(series, now, hours, pane=True)
        except (OSError, ValueError):
            continue
    with _lock:                          # forget transcripts and projects no longer there
        for path in [k for k in _panes if k not in seen]:
            del _panes[path]
        for project in [k for k in _series if k not in convs]:
            del _series[project]
    termctx.forget_gone()


def _audit(repo, now):
    from . import tokaudit_tick          # late: it reaches jobtokens, which imports this module
    try:
        return tokaudit_tick.board_info(repo, config.load(), now) if repo else None
    except (SystemExit, Exception):      # noqa: BLE001 - never break the board
        return None


def annotate(root, runs, repos, now):
    """Adds `tokens` to each run and `tokens` / `tokens_7d` / `tokens_24h` / `tokens_1h` / `panes` / `panes_7d` /
    `alerts` to each repo; returns the top-level `usage` {total_7d, total_24h, total_1h,
    by_repo: [{project, total_7d}] in repo order, then `other_repos`'s, other_repos: [{project, repo, runs: 0, and a
    repo's usage fields}]: repos the Terminal tab knows that have interactive usage but no runs}. The totals include
    them; `repos` stays one per project with runs."""
    th = _thresholds()
    hours = th["usage_burn_hours"]
    per = {}                             # project -> _Repo
    seen, ran = set(), {}                # ran: project -> [(path, _Sess)] of its run sessions
    skip = tokaudit_state.excluded()     # the token audits' follow-up runs: shown, never in an alert
    where = {}                           # real repo path -> project, for the interactive sessions
    for r in runs:
        if r.get("repo"):
            where.setdefault(os.path.realpath(r["repo"]), r["project"])
        sess = run_sessions(root, r["id"])
        tok = _empty()
        p = per.setdefault(r["project"], _Repo())
        for name, s in sess:
            path = os.path.join(root, r["id"], "sessions", name)
            seen.add(path)
            ran.setdefault(r["project"], []).append((path, s))
            series = s.series
            _add(tok, series.own, series.usd)
            p.add(series, now, hours, alert=r["id"] not in skip)
        if sess and r.get("status") == "running" and r["id"] not in skip:
            p.ctx = max(p.ctx, sess[-1][1].context())
        r["tokens"] = tok
    known = {}                           # a repo the Terminal tab knows, without runs: real path -> its name
    for path in termctx.known_repos():
        if path not in where and os.path.basename(path):
            where[path] = known[path] = os.path.basename(path)
    _add_interactive(per, where, ran, now, hours)
    listed = {repo["project"] for repo in repos}
    others = {}                          # project -> its entry; two folders of one name are one, like runs' repos
    for path, project in sorted(known.items()):
        if project not in listed and project in per and per[project].all["total"]:
            others.setdefault(project, {"project": project, "repo": path, "runs": 0})
    others = [others[k] for k in sorted(others)]
    totals = {"total_7d": _empty(), "total_24h": _empty(), "total_1h": _empty()}
    by = []
    for repo in [*repos, *others]:
        p = per.get(repo["project"]) or _Repo()
        repo.update(tokens=p.all, tokens_7d=p.d7, tokens_24h=p.h24, tokens_1h=p.h1, panes=p.panes,
                    panes_7d=p.panes_7d, alerts=alerts_of(p.a7, p.burn, p.before, p.ctx, th),
                    audit=_audit(repo.get("repo"), now))
        for key, t in (("total_7d", p.d7), ("total_24h", p.h24), ("total_1h", p.h1)):
            _merge(totals[key], t)
        by.append({"project": repo["project"], "total_7d": p.d7["total"]})
    with _lock:                          # forget files no longer listed (run dirs removed)
        for path in [k for k in _cache if k.startswith(root + os.sep) and k not in seen]:
            del _cache[path]
    return dict(totals, by_repo=by, other_repos=others)
