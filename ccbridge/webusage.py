# -*- coding: utf-8 -*-
"""Token usage for the run board (`runs.json`): per session, run, repo, and the cache / burn alerts.

Every beacon run dir `<beacon_runs>/<run>/sessions/*.jsonl` holds one Claude Code session's stream-json per file.
A session's usage is its final `{"type":"result"}` event's `modelUsage` summed over models (every turn and subagent;
`usage` only without it: the last turn) (+ `total_cost_usd`), less the largest of an earlier file of the run resuming
it (`--resume` restores both: `websums.resumed`); one without (killed) sums its assistant messages' `message.usage`
(subagents' too), each `message.id` once (the last event per id wins).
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
stopped (at a line boundary), so a poll reads just the new lines; one that changed without growing, was replaced, or no
longer has the `CHECK` bytes last read (rewritten in place to a longer text) is read again. The sums made of them are kept between builds (`websums`). The first
read of an interactive transcript above `PANE_TAIL` starts that far from its end. Unreadable / malformed lines are
skipped, never fatal. `annotate` adds `tokens` to each run, `tokens` / `tokens_7d` / `tokens_24h` / `tokens_1h` /
`panes` / `panes_7d` / `alerts` to each repo and returns the top-level `usage`."""
import bisect
import datetime
import hashlib
import json
import os
import re
import threading

from . import config, ext, jobscan, localmodel, repoid, termalias, termctx, usage_split, webcache, webparts, websums
from .websums import DAY, HOUR, KEYS, compact  # noqa: F401 - re-exported

SRC = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
       "cache_read": "cache_read_input_tokens", "output": "output_tokens"}
NAME_TS = re.compile(r"(\d{8}-\d{6})")
CTX_TURNS = 20
READ_CHUNK = 1 << 20
CHECK = 256 * 1024          # a grown file is compared this far back, not whole: that costs 0.2 ms
LINE_MAX = termctx.LINE_MAX
PANE_TAIL = 64 * 1024 * 1024
ZERO = (0, 0, 0, 0)
_cache = {}                 # path -> _Sess (run session files)
_panes = {}                 # path -> _Sess (interactive transcripts)
_series = {}                # project -> websums.Claims of its interactive conversations
_sums = {}                  # (root, run id) -> websums.Run; (root, project, "panes") -> one, too; (.., "repo") -> websums.Repo
_names = {}                 # (root, run id) -> the names of its session files at the last build
_lists = []                 # the project folders' listings of the last build
_dirs = set()               # the folders listed for interactive conversations (`webcache.listing`)
_lock = threading.Lock()
_building = threading.Lock()            # `annotate`, whole: what it keeps has one writer


def _counters(u):
    out = []
    for k in KEYS:
        v = u.get(SRC[k]) if isinstance(u, dict) else None
        out.append(int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0)
    return tuple(out)


class _Series:
    """An immutable snapshot of one session's usage over time: times (sorted) and running sums of the messages'
    counters, plus the session's own counters (`result`'s, else the sums)."""
    __slots__ = ("times", "sums", "own", "usd", "every", "count", "shared", "split")

    def __init__(self, msgs, result=None, usd=0.0, fallback=None, models=None):
        self.split = usage_split.Split(msgs := tuple(msgs), result, usd, fallback, models)       # a message: (counters, time, model, its list price)
        raw = [(m[1] if m[1] is not None else fallback, m[0]) for m in msgs]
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
    """One session file's running parse state; `mark`: (end, length, hash) of the last bytes read."""
    __slots__ = ("size", "mtime", "ino", "offset", "mark", "skip", "msgs", "result", "usd", "ctx", "ts", "series", "sid", "prior", "models")

    def __init__(self, ts, offset=0):
        self.size, self.mtime, self.ino, self.mark = 0, 0, 0, None
        self.offset, self.skip = offset, offset > 0          # a read starting mid-file drops its first partial line
        self.msgs, self.result, self.usd, self.ctx, self.ts, self.sid, self.prior, self.models, self.series = {}, None, 0.0, [], ts, None, None, None, _Series(())

    def feed(self, line):
        if b'"usage"' not in line or len(line) > LINE_MAX:
            return
        try:
            e = json.loads(line)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return
        if not isinstance(e, dict):
            return
        self.sid = e["session_id"] if isinstance(e.get("session_id"), str) else self.sid
        if localmodel.local_event(e):       # this machine's own model: never in the plan's tokens
            return
        if e.get("type") == "result" and isinstance(e.get("usage"), dict):
            self.result = jobscan.model_usage(e) or _counters(e["usage"])   # `usage` alone: the last turn only
            self.models, c = usage_split.of_result(e), e.get("total_cost_usd")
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
            self.msgs[mid] = (c, t.timestamp() if t else None, *usage_split.of_message(m, c))
            self.ctx[-1] = c[0] + c[1] + c[2]
            del self.ctx[:-CTX_TURNS]

    def snapshot(self):
        r, usd = websums.less(self.result, self.usd, self.prior)     # prior: the session's running total before this file
        self.series = _Series(self.msgs.values(), r, usd, self.ts, usage_split.less(self.models, self.prior))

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


def _read_on(f, s):
    """The bytes before `s.offset` that were read last, or None when the file has others there now."""
    end, n, digest = s.mark
    f.seek(end - n)
    old = f.read(n)
    return old[:max(0, n - (end - s.offset))] if hashlib.sha256(old).digest() == digest else None


def session(path, cache=None, tail_max=None):
    """The parse state of one session file, read only as far as it changed since the last call."""
    cache = _cache if cache is None else cache
    try:
        st = os.stat(path)
    except OSError:
        return None
    s = cache.get(path)
    if s is not None and s.mtime == st.st_mtime_ns and s.size == st.st_size and s.ino == st.st_ino:
        return s
    with _lock:
        s = cache.get(path)
        try:
            with open(path, "rb") as f:
                last = _read_on(f, s) if s is not None and st.st_size > s.size and st.st_ino == s.ino else None
                if last is None:
                    start = max(0, st.st_size - tail_max) if tail_max else 0
                    s, last = _Sess(_name_ts(os.path.basename(path)), start), b""
                s.ino = 0                            # a read that fails half way: all of it again next time
                f.seek(s.offset)
                tail = b""
                while True:
                    buf = f.read(READ_CHUNK)
                    if not buf:
                        break
                    last = (last + buf)[-CHECK:]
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
        s.snapshot()
        s.mark = (s.offset + len(tail), len(last), hashlib.sha256(last).digest())
        s.size, s.mtime, s.ino = st.st_size, st.st_mtime_ns, st.st_ino       # last: the check without the lock reads them
        cache[path] = s
        return s


def _listing(folder, seen):
    seen.add(folder)
    _dirs.add(folder)
    return webcache.listing(folder)


def interactive_series(project, convs, seen, ran=()):
    """[_Series], one per conversation of `convs` [(session id, transcript)] over its transcript and its subagents'
    files; a `message.id` counts once across all of them (a forked or resumed conversation repeats its history) and
    not at all when one of the repo's run sessions `ran` has it (a worker's history, forked)."""
    loaded = []
    for sid, first in sorted(convs):
        subs, files = first[:-len(".jsonl")] + "/subagents", []
        for path in (first, *(f"{subs}/{n}" for n in _listing(subs, seen))):
            s = session(path, _panes, PANE_TAIL)
            if s is not None:
                seen.add(path)
                files.append(s)
        loaded.append((sid, files))
    if project not in _series:
        _series[project] = websums.Claims(_Series)
    return _series[project].series(ran, loaded)


def run_sessions(root, rid):
    """[_Sess] of one run dir, oldest first (by file name)."""
    d = f"{root}/{rid}/sessions"
    names, old = webcache.listing(d), _names.get((root, rid), ())
    if names is not old:
        _drop(d, set(old).difference(names))
        _names[(root, rid)] = names
    return websums.resumed([s for s in [session(f"{d}/{n}") for n in names] if s is not None], _lock)


def _drop(d, names):
    with _lock:
        for n in names:
            _cache.pop(f"{d}/{n}", None)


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


def _interactive(where, seen):
    """{project: [(session id, transcript)]} of the interactive conversations of `where`'s repo paths, each once; one
    still under a renamed repo's old path is that repo's (`termalias`)."""
    found, renames, lists = {}, termalias.renames(), []     # found: session id -> (project, transcript)
    where = termalias.with_old_paths(where, renames)
    for path in where:
        try:
            folder = termctx.project_dir(path)
            lists.append(_listing(str(folder), seen))
            for name in lists[-1]:
                f = f"{folder}/{name}"
                project = termalias.project_of(path, f, where, renames) if termctx.entrypoint(f) == "cli" else None
                if project:
                    found.setdefault(name[:-len(".jsonl")], (project, f))
        except Exception:                # noqa: BLE001 - an unreadable folder or launcher must not break the board
            continue
    try:
        for path, sid in termctx.pane_sessions():
            if where.get(path) and sid not in found:
                f = termctx.locate(path, sid)
                if f is not None and termctx.entrypoint(str(f)) != "sdk-cli":
                    found[sid] = (where[path], str(f))
    except Exception:                    # noqa: BLE001 - same
        pass
    if lists != _lists:                  # some transcript came or went
        _lists[:] = lists
        termctx.forget_gone()
    out = {}
    for sid, (project, f) in found.items():
        out.setdefault(project, []).append((sid, f))
    return out


def _pane_sums(root, where, ran, now, hours):
    """{project: websums.Run} of each project's interactive conversations."""
    seen, out = set(), {}                # seen: the transcripts and folders of this build
    convs = _interactive(where, seen)
    for project, found in convs.items():
        try:
            series = interactive_series(project, found, seen, ran.get(project, ()))
        except (OSError, ValueError):
            continue
        if series:
            out[project] = _kept((root, project, "panes"), series, now, hours)
    with _lock:                          # forget transcripts and projects no longer there
        for path in [k for k in _panes if k not in seen]:
            del _panes[path]
        for project in [k for k in _series if k not in convs]:
            del _series[project]
    for folder in _dirs - seen:
        _dirs.discard(folder)
        webcache.forget_list(folder)
    return out


def _kept(key, series, now, hours):
    """The sums of `series`, the last build's while they hold."""
    got = _sums.get(key)
    if got is None or not got.holds(series, now, hours):
        got = _sums[key] = websums.Run(list(series), now, hours)
    return got


def _audit(repo, now, cfg, renames):
    """`cfg`: the loaded config, None when it is broken (then no repo shows its audit)."""
    if not repo or cfg is None:
        return None
    return ext.call("tokaudit", "board_info", repo, cfg, now, renames)    # never raises: never breaks the board


def annotate(root, runs, repos, now, reals=None):
    """Adds `tokens` to each run and `tokens` / `tokens_7d` / `tokens_24h` / `tokens_1h` / `panes` / `panes_7d` /
    `alerts` to each repo; returns the top-level `usage` {total_7d, total_24h, total_1h,
    by_repo: [{project, total_7d}] in repo order, then `other_repos`'s, other_repos: [{project, repo, runs: 0, and a
    repo's usage fields}]: repos the Terminal tab knows that have interactive usage but no runs}. The totals include
    them; `repos` stays one per project with runs. `reals`: the build's real paths (`webparts.Reals`)."""
    with _building:
        return _annotate(root, runs, repos, now, webparts.Reals() if reals is None else reals)


def _annotate(root, runs, repos, now, reals):
    th = _thresholds()
    hours = th["usage_burn_hours"]
    parts, ran, ctx = {}, {}, {}         # project -> its runs' [(sums, alert?)], their [_Sess], largest context per turn
    keys = set()                         # of `_sums`, used by this build
    skip = ext.call("tokaudit", "excluded", default=set())   # the token audits' follow-up runs: shown, never in an alert
    where = {}                           # real repo path -> project, for the interactive sessions
    for r in runs:
        rid, project = r["id"], r["project"]
        if r.get("repo") and (real := reals[r["repo"]]) not in where:       # `repo` is its first clone: the others count as well
            where.update((p, project) for p in (real, *repoid.clones(real)) if p not in where)
        sess = run_sessions(root, rid)
        keys.add((root, rid))
        part = _kept((root, rid), [s.series for s in sess], now, hours)
        parts.setdefault(project, []).append((part, rid not in skip))
        ran.setdefault(project, []).extend(sess)
        if sess and r.get("status") == "running" and rid not in skip:
            ctx[project] = max(ctx.get(project, 0.0), sess[-1].context())
        r["tokens"] = dict(part.tokens)
    known = {}                           # a repo the Terminal tab knows, without runs: real path -> its name
    for path in termctx.known_repos():
        if path not in where and os.path.basename(path):
            where[path] = known[path] = repoid.label(path)
    panes, per = _pane_sums(root, where, ran, now, hours), {}
    for project in {*parts, *panes}:
        keys |= {(root, project, "panes"), (root, project, "repo")}
        mine, got = (parts.get(project, []), panes.get(project)), _sums.get((root, project, "repo"))
        if got is None or not got.holds(*mine):
            got = _sums[(root, project, "repo")] = websums.Repo(*mine)
        per[project] = got
    listed = {repo["project"] for repo in repos}
    others = {}                          # project -> its entry; two folders of one name are one, like runs' repos
    for path, project in sorted(known.items()):
        if project not in listed and project in per and per[project].all["total"]:
            others.setdefault(project, {"project": project, "repo": path, "runs": 0})
    others = [others[k] for k in sorted(others)]
    totals = {"total_7d": websums.empty(), "total_24h": websums.empty(), "total_1h": websums.empty()}
    try:
        cfg, renames = config.load(), termalias.renames()
    except (SystemExit, Exception):      # noqa: BLE001 - a broken config.json must not break the board
        cfg = renames = None
    by, counted = [], set()
    for repo in [*repos, *others]:
        p = per.get(repo["project"]) or websums.Repo()
        repo.update(tokens=dict(p.all), tokens_7d=dict(p.d7), tokens_24h=dict(p.h24), tokens_1h=dict(p.h1),
                    panes=dict(p.panes), panes_7d=dict(p.panes_7d),
                    alerts=alerts_of(p.a7, p.burn, p.before, ctx.get(repo["project"], 0.0), th),
                    audit=_audit(repo.get("repo"), now, cfg, renames))
        if repo["project"] in counted:     # a second row of one name (`webruns.listed_repos`): its usage is the first's
            continue
        counted.add(repo["project"])
        for key, t in (("total_7d", p.d7), ("total_24h", p.h24), ("total_1h", p.h1)):
            websums.merge(totals[key], t)
        by.append({"project": repo["project"], "total_7d": p.d7["total"]})
    _forget(root, keys)
    return dict(totals, by_repo=by, other_repos=others)


def _forget(root, keys):
    """Drops what is kept of this root's runs that are gone (`keys`: what this build used of `_sums`)."""
    for k in [k for k in _sums if k[0] == root and k not in keys]:
        del _sums[k]
    for k in [k for k in _names if k[0] == root and k not in keys]:
        d = f"{root}/{k[1]}/sessions"
        _drop(d, _names.pop(k))
        webcache.forget_list(d)
