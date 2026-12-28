# -*- coding: utf-8 -*-
"""The Map's file reads (`mapfacts`): each file parsed once per (mtime_ns, size, inode), a run's session files read on
from where the last read stopped. A missing or half-written file reads as `missing`, never an error. `mapfacts` calls
these under its own lock (one reader at a time). Not `webread`: its cache keeps one derived value per path, and the
board derives another one from the same graph.json. Standard library only."""
import calendar
import datetime
import functools
import json
import os
import re
import time

from . import jobtokens

LINE_MAX = 32 * 1024 * 1024
CACHE_MAX = 20000
ASKED = re.compile(r"question #(\d+) recorded for the human")
FAMILY = re.compile(r"haiku|sonnet|opus|fable")
_cache, _sessions = {}, {}


def kept(path, make, missing=None):
    """make(bytes of `path`), the same object while (mtime_ns, size, inode) hold; `missing` when unreadable."""
    path = str(path)
    try:
        with open(path, "rb") as fh:
            st = os.fstat(fh.fileno())
            key = (st.st_mtime_ns, st.st_size, st.st_ino)
            hit = _cache.get(path)
            if hit and hit[0] == key:
                return hit[1]
            val = make(fh.read())
    except (OSError, ValueError, RecursionError):
        return missing
    if len(_cache) > CACHE_MAX:
        _cache.clear()
    _cache[path] = (key, val)
    return val


def obj(raw):
    d = json.loads(raw.decode("utf-8"))
    if not isinstance(d, dict):
        raise ValueError("not an object")
    return d


def text(raw):
    return raw.decode("utf-8", "replace")


def num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def string(v):
    return v if isinstance(v, str) else ""


def dicts(v):
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def stamp(s):
    """An ISO time ("...+0700", "...+07:00", "...Z") as unix seconds, None when it is none."""
    return _stamp(string(s))


@functools.lru_cache(maxsize=CACHE_MAX)
def _stamp(s):
    s = re.sub(r"\.\d+", "", s)
    try:
        if s.endswith("Z"):
            return float(calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ")))
        return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


def entries(folder):
    try:
        return sorted(os.listdir(str(folder)))
    except OSError:
        return []


def family(model):
    m = FAMILY.search(string(model).lower())
    return m.group(0) if m else "other" if string(model) else ""


# --- one session file: {"asks": {question number: time}, "models": {family: (tokens, usd or None)}, "lab": tool calls}
def session(path):
    """Read on from where the last read stopped (the file only grows while its run lives)."""
    try:
        st = os.stat(path)
        s = _sessions.get(path)
        if s and s["key"] == (st.st_ino, st.st_size, st.st_mtime_ns):
            return s
        if not s or s["key"][0] != st.st_ino or st.st_size <= s["at"]:
            s = {"at": 0, "asks": {}, "models": {}, "model": "", "lab": 0, "calls": set()}
        with open(path, "rb") as fh:
            fh.seek(s["at"])
            while True:
                line = fh.readline(LINE_MAX)
                if not line.endswith(b"\n"):
                    break
                s["at"] += len(line)
                if b"mcp__" in line or b"recorded for the human" in line or b'"modelUsage"' in line or b'"init"' in line:
                    _line(s, line)
        s["key"] = (st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return None
    _sessions[path] = s
    return s


def _line(s, line):
    try:
        d = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return
    if not isinstance(d, dict):
        return
    if d.get("type") == "system" and d.get("subtype") == "init":
        s["model"] = family(d.get("model")) or s["model"]
    if d.get("type") == "result" and isinstance(d.get("modelUsage"), dict):
        s["models"] = {}
        for name, u in d["modelUsage"].items():
            if isinstance(u, dict):
                old = s["models"].get(family(name) or "other", (0, 0.0))
                n = sum(num(u.get(k)) or 0 for k in ("inputTokens", "outputTokens", "cacheReadInputTokens",
                                                      "cacheCreationInputTokens"))
                s["models"][family(name) or "other"] = (old[0] + n, old[1] + (num(u.get("costUSD")) or 0.0))
    msg = d.get("message")
    for c in dicts(msg.get("content")) if isinstance(msg, dict) else ():
        name = string(c.get("name"))
        if c.get("type") == "tool_use" and name == "mcp__beacon__ask":
            s["calls"].add(c.get("id"))
        elif c.get("type") == "tool_use" and name.startswith(("mcp__labhand__", "mcp__mast__")):
            s["lab"] += 1
        elif c.get("type") == "tool_result" and c.get("tool_use_id") in s["calls"]:    # never a text that only says so
            m, at = ASKED.search(json.dumps(c.get("content"))), stamp(d.get("timestamp"))
            if m and at is not None:
                s["asks"][int(m.group(1))] = at


def sums(r, m, res):
    """`r`, a job's row, with its tokens, its price and its models: from its result `res`, shared out by what its session files `r["seen"]` tell."""
    u, local = jobtokens.clean(res.get("usage")), m.get("model") == "local"
    if u:
        r["tokens"], r["usd"] = u["total"], u["usd"]
        if res.get("why") == "interrupted":            # cut off: its last session has no price
            r["usd"] = None
    share, name = {}, "local" if local else family(m.get("model"))
    for s in r["seen"]:
        name = name or s["model"]
        for f, (n, usd) in s["models"].items():
            a = share.get(f, (0, 0.0))
            share[f] = (a[0] + n, a[1] + usd)
    if local or not share:
        share = {name or "other": (1, 1.0)}
    r["model"] = max(share, key=lambda f: share[f])
    for i, k in enumerate(("tokens", "usd")):
        whole = sum(v[i] for v in share.values())
        for f, v in share.items():
            part = v[i] / whole if whole else 1.0 if f == r["model"] else 0.0
            r["models"].setdefault(f, {})[k] = None if r[k] is None else r[k] * part
    if local:                                          # the plan did not pay for these
        r["tokens"], r["usd"] = 0, 0.0
    return r
