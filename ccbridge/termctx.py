# -*- coding: utf-8 -*-
"""The Terminal tab's context meter: how full a Claude Code pane's conversation is, and its tokens today.

A claude pane runs one stable conversation (`termlaunch.session_for`: `~/.ccbridge/term/sessions.json`, key
"<real repo path>#<pane>"), which Claude Code writes to `<config dir>/projects/<encoded cwd>/<session id>.jsonl`
(encoded cwd: every character but [A-Za-z0-9] -> "-"; else any project directory holding that file).
`usage(repo_path, pane)` -> {"context_tokens", "tokens_today"}:
- context_tokens: the last assistant `message.usage`'s input + cache creation + cache read tokens (what the next
  turn sends), None while the conversation has no assistant turn yet;
- tokens_today: input + output + cache creation + cache read tokens of every assistant message (counted once per
  `message.id`: Claude Code writes one line per content block) whose timestamp falls on today's local date.
Cheap (it runs on every pane list): the file is read incrementally from where the last read stopped, cached by
(path, size, mtime); a first read of a file larger than `TAIL_MAX` starts at its last `TAIL_MAX` bytes (tokens today
then count only that tail); a file that shrank (rewritten) is read again. Read-only; standard library only."""
import datetime
import json
import os
import re
import threading
from pathlib import Path

TAIL_MAX = 4 * 1024 * 1024
LINE_MAX = 4 * 1024 * 1024          # a longer line (a huge tool result) is skipped
_cache = {}
_guard = threading.Lock()


def session_id(repo_path, pane):
    """The pane's conversation id from sessions.json (read-only, no new id), or None."""
    from . import termlaunch
    try:
        with open(termlaunch.term_dir() / "sessions.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    sid = data.get(f"{os.path.realpath(str(repo_path))}#{int(pane)}") if isinstance(data, dict) else None
    return sid if isinstance(sid, str) and termlaunch._UUID.fullmatch(sid) else None


def transcript(repo_path, sid, config_dir=None):
    """The conversation's .jsonl path, or None when Claude Code has not written it (yet)."""
    from . import termlaunch
    root = Path(config_dir) if config_dir else termlaunch._claude_config_dir()
    projects = root / "projects"
    first = projects / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(repo_path))) / f"{sid}.jsonl"
    if first.is_file():
        return first
    return next(iter(sorted(projects.glob(f"*/{sid}.jsonl"))), None)


def _local_day(ts):
    try:
        t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.astimezone().date()


def _num(u, k):
    v = u.get(k)
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _feed(c, line, today):
    try:
        d = json.loads(line)
    except ValueError:
        return
    if not isinstance(d, dict) or d.get("type") != "assistant" or not isinstance(d.get("message"), dict):
        return
    m = d["message"]
    u = m.get("usage")
    if not isinstance(u, dict) or m.get("model") == "<synthetic>":
        return                              # API errors / interruptions: zero usage, not the context (review R2 D02)
    ctx = _num(u, "input_tokens") + _num(u, "cache_creation_input_tokens") + _num(u, "cache_read_input_tokens")
    if not ctx and not _num(u, "output_tokens"):
        return
    if d.get("isSidechain") is not True:    # a subagent's turn is its own context, not the pane's
        c["ctx"] = ctx
    if _local_day(d.get("timestamp")) != today:
        return
    mid = m.get("id") if isinstance(m.get("id"), str) else None
    if mid is not None:
        if mid in c["ids"]:
            return
        c["ids"].add(mid)
    c["today"] += ctx + _num(u, "output_tokens")


def read_usage(path, today=None):
    """{"context_tokens", "tokens_today"} of one transcript file (incremental, cached)."""
    today = today or datetime.date.today()
    path = str(path)
    try:
        st = os.stat(path)
    except OSError:
        return {"context_tokens": None, "tokens_today": 0}
    with _guard:
        c = _cache.get(path)
        if c is None or st.st_size < c["off"] or c.get("ino") != st.st_ino:
            c = {"off": max(0, st.st_size - TAIL_MAX), "skip": st.st_size > TAIL_MAX, "ctx": None, "today": 0,
                 "ids": set(), "day": today, "sig": None, "ino": st.st_ino}
            _cache[path] = c
        if c["day"] != today:                         # a new day: yesterday's tokens no longer count
            c.update(day=today, today=0, ids=set())
        sig = (st.st_size, st.st_mtime_ns)
        if sig != c["sig"]:
            try:
                with open(path, "rb") as fh:
                    fh.seek(c["off"])
                    data = fh.read(st.st_size - c["off"])
            except OSError:
                data = b""
            end = data.rfind(b"\n") + 1               # a half-written last line waits for the next read
            lines = data[:end].split(b"\n")
            if c["skip"] and end:                     # a tail read starts mid-line
                lines, c["skip"] = lines[1:], False
            for line in lines:
                if line and len(line) <= LINE_MAX:
                    _feed(c, line, today)
            c["off"] += end
            c["sig"] = sig if end == len(data) else None
        return {"context_tokens": c["ctx"], "tokens_today": c["today"]}


def usage(repo_path, pane, config_dir=None, today=None):
    """The context meter of a claude pane (see the module docstring); zeros when it has no conversation yet."""
    sid = session_id(repo_path, pane)
    path = transcript(repo_path, sid, config_dir) if sid else None
    if path is None:
        return {"context_tokens": None, "tokens_today": 0}
    return read_usage(path, today)


def pane_entry(key, rp, p):
    """One entry of GET /api/term/panes: `termsess.status`, plus prefs and the context meter for a claude pane."""
    from . import termsess
    st = termsess.status(key, p)
    if st["kind"] == "claude":
        st.update(termsess.prefs(key, p))
        try:
            st.update(usage(rp, p))
        except (OSError, ValueError):
            st.update(context_tokens=None, tokens_today=0)
    return st
