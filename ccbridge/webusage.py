# -*- coding: utf-8 -*-
"""Token usage for the run board (`runs.json`): per session, run, repo, and the cache / burn alerts.

Every beacon run dir `<beacon_runs>/<run>/sessions/*.jsonl` holds one Claude Code session's stream-json per file.
A session's usage is its final `{"type":"result"}` event's `usage` (+ `total_cost_usd`); a session without one
(killed) sums its assistant messages' `message.usage`, each `message.id` once (the last event per id wins).
Four counters: input, cache_write, cache_read, output; total = their sum. A session's time is the timestamp in its
file name (`YYYYMMDD-HHMMSS-...`, local time), never the file's mtime.

Each file is parsed once per (size, mtime_ns); a file that only grew is read on from where the last read stopped
(at a line boundary), so a poll while a job runs reads just the new lines. Unreadable / malformed lines are skipped,
never fatal. `annotate` adds `tokens` to each run, `tokens` / `tokens_7d` / `tokens_24h` / `alerts` to each repo
and returns the top-level `usage`."""
import datetime
import json
import os
import re
import threading

from . import config

KEYS = ("input", "cache_write", "cache_read", "output")
SRC = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
       "cache_read": "cache_read_input_tokens", "output": "output_tokens"}
NAME_TS = re.compile(r"(\d{8}-\d{6})")
CTX_TURNS = 20
DAY = 86400.0
READ_CHUNK = 1 << 20
_cache = {}                 # path -> _Sess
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


class _Sess:
    """One session file's running parse state."""
    __slots__ = ("size", "mtime", "offset", "msgs", "result", "usd", "ctx", "ts")

    def __init__(self, ts):
        self.size = self.mtime = self.offset = 0
        self.msgs, self.result, self.usd, self.ctx, self.ts = {}, None, 0.0, [], ts

    def feed(self, line):
        if b'"usage"' not in line:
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
            self.msgs[mid] = c
            self.ctx[-1] = c[0] + c[1] + c[2]
            del self.ctx[:-CTX_TURNS]

    def counters(self):
        if self.result is not None:
            return self.result
        return tuple(sum(c[i] for c in self.msgs.values()) for i in range(4))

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


def session(path):
    """The parse state of one session file, read only as far as it changed since the last call."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    with _lock:
        s = _cache.get(path)
        if s is not None and (s.size, s.mtime) == (st.st_size, st.st_mtime_ns):
            return s
        if s is None or st.st_size < s.offset:
            s = _Sess(_name_ts(os.path.basename(path)))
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
                        s.feed(line)
                        s.offset += len(line) + 1
                if tail.rstrip().endswith(b"}"):      # a last line without its newline yet: counted now, read
                    s.feed(tail)                      # again once it grows (feeding an event twice is a no-op)
        except OSError:
            return _cache.get(path)
        s.size, s.mtime = st.st_size, st.st_mtime_ns
        _cache[path] = s
        return s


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


def _add(acc, s):
    c = s.counters()
    for k, v in zip(KEYS, c):
        acc[k] += v
    acc["total"] += sum(c)
    acc["usd"] = round(acc["usd"] + s.usd, 4)
    acc["sessions"] += 1


def _thresholds():
    d = config.DEFAULTS
    try:
        cfg = config.load()
    except (SystemExit, Exception):      # noqa: BLE001 - a broken config.json must not break the board
        cfg = d
    out = {}
    for k in ("usage_min_tokens", "usage_cache_hit_min", "usage_cache_write_max", "usage_burn_factor",
              "usage_burn_min", "usage_ctx_max"):
        try:
            out[k] = float(cfg.get(k, d[k]))
        except (TypeError, ValueError):
            out[k] = float(d[k])
    return out


def alerts_of(t7, t24, before7, ctx, th):
    """The repo's alerts: tokens 7 d / 24 h, tokens in the 7 days before the last 24 h, its running jobs' context
    per turn (largest), thresholds."""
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
    day = before7 / 7.0
    if t24 >= th["usage_burn_min"] and t24 >= th["usage_burn_factor"] * day:
        why = f"{t24 / day:.1f}x its usual day" if day else "nothing the 7 days before"
        out.append({"kind": "burn", "level": "warn", "value": t24, "text": f"{compact(t24)} tokens in 24 h, {why}"})
    if ctx > th["usage_ctx_max"]:
        out.append({"kind": "burn", "level": "warn", "value": int(ctx), "text": f"job context {compact(ctx)} per turn"})
    return out


def annotate(root, runs, repos, now):
    """Adds `tokens` to each run and `tokens` / `tokens_7d` / `tokens_24h` / `alerts` to each repo; returns the
    top-level `usage` {total_7d, by_repo: [{project, total_7d}] in repo order}."""
    th = _thresholds()
    per = {}                             # project -> [all, 7d, 24h, tokens 8d..1d ago, max ctx of running jobs]
    seen = set()
    for r in runs:
        sess = run_sessions(root, r["id"])
        tok = _empty()
        p = per.setdefault(r["project"], [_empty(), _empty(), _empty(), 0, 0.0])
        for name, s in sess:
            seen.add(os.path.join(root, r["id"], "sessions", name))
            _add(tok, s)
            _add(p[0], s)
            if s.ts is None:
                continue
            age = now - s.ts
            if age < 7 * DAY:
                _add(p[1], s)
            if age < DAY:
                _add(p[2], s)
            elif age < 8 * DAY:
                p[3] += sum(s.counters())
        if sess and r.get("status") == "running":
            p[4] = max(p[4], sess[-1][1].context())
        r["tokens"] = tok
    total = _empty()
    by = []
    for repo in repos:
        p = per.get(repo["project"]) or [_empty(), _empty(), _empty(), 0, 0.0]
        repo.update(tokens=p[0], tokens_7d=p[1], tokens_24h=p[2],
                    alerts=alerts_of(p[1], p[2]["total"], p[3], p[4], th))
        for k in total:
            total[k] = round(total[k] + p[1][k], 4) if k == "usd" else total[k] + p[1][k]
        by.append({"project": repo["project"], "total_7d": p[1]["total"]})
    with _lock:                          # forget files no longer listed (run dirs removed)
        for path in [k for k in _cache if k.startswith(root + os.sep) and k not in seen]:
            del _cache[path]
    return {"total_7d": total, "by_repo": by}
