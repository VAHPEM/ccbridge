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
The run board's usage (`webusage`) also takes `project_dir`, `locate`, `entrypoint`, `with_subagents` and
`known_repos` from here.
Cheap (it runs on every pane list): the file is read incrementally from where the last read stopped, cached by
(path, size, mtime); a first read of a file larger than `TAIL_MAX` starts at its last `TAIL_MAX` bytes (tokens today
then count only that tail); a file that shrank (rewritten) is read again. Read-only; standard library only."""
import datetime
import json
import os
import re
import threading
import time
from pathlib import Path

TAIL_MAX = 4 * 1024 * 1024
LINE_MAX = 4 * 1024 * 1024          # a longer line (a huge tool result) is skipped
HEAD_LINES = 50                     # `entrypoint` is looked for in a transcript's first lines only
RESCAN = 60.0                       # seconds before a conversation found nowhere is searched in every folder again
_cache = {}
_kinds = {}                         # transcript path -> (inode, size, entrypoint or None)
_elsewhere = {}                     # (projects dir, session id) -> (searched at, transcript or None)
_guard = threading.Lock()


def _sessions():
    """{"<real repo path>#<pane>": session id} of sessions.json, valid ids only. Creates nothing."""
    from . import config, termlaunch
    try:
        with open(config.home() / "term" / "sessions.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str) and termlaunch._UUID.fullmatch(v)}


def session_id(repo_path, pane):
    """The pane's conversation id from sessions.json (read-only, no new id), or None."""
    from . import eureka_ids
    return _sessions().get(f"{os.path.realpath(str(repo_path))}#{eureka_ids.norm(pane)}")


def pane_sessions():
    """[(real repo path, session id)] of every claude pane that has a conversation id."""
    return [(k.rsplit("#", 1)[0], sid) for k, sid in sorted(_sessions().items()) if "#" in k]


def known_repos():
    """Real paths of the existing folders the Terminal tab knows: its registry (`term/repos.json`) and the repos with
    a pane conversation (task repos are the board's runs). Reads only: unlike `termrepos`, creates nothing."""
    from . import config
    try:
        with open(config.home() / "term" / "repos.json", encoding="utf-8") as f:
            rows = json.load(f)["repos"]
        paths = [r.get("path") for r in rows if isinstance(r, dict)]
    except (OSError, ValueError, KeyError, TypeError):
        paths = []
    try:
        paths += [path for path, _ in pane_sessions()]
    except Exception:                    # noqa: BLE001 - an unimportable launcher must not break the board
        pass
    real = {os.path.realpath(p) for p in paths if isinstance(p, str) and os.path.isabs(p) and "\0" not in p}
    return sorted(p for p in real if os.path.isdir(p))


def transcripts(repo_path, sid, config_dir=None):
    """The conversation's files: its transcript, then its subagents' (`<sid>/subagents/*.jsonl`); [] when Claude
    Code has not written it."""
    first = transcript(repo_path, sid, config_dir)
    return with_subagents(first) if first else []


def with_subagents(first):
    """A transcript, then its conversation's subagents' files."""
    return [first, *sorted(first.with_suffix("").glob("subagents/*.jsonl"))]


def project_dir(repo_path, config_dir=None):
    """Claude Code's project folder of a repo path: `<config dir>/projects/<encoded real path>`."""
    from . import termlaunch
    root = Path(config_dir) if config_dir else termlaunch._claude_config_dir()
    return root / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(repo_path)))


def transcript(repo_path, sid, config_dir=None):
    """The conversation's .jsonl path, or None when Claude Code has not written it (yet)."""
    folder = project_dir(repo_path, config_dir)
    first, projects = folder / f"{sid}.jsonl", folder.parent
    if first.is_file():
        return first
    return next(iter(sorted(projects.glob(f"*/{sid}.jsonl"))), None)


def locate(repo_path, sid):
    """`transcript`, cheap enough for every poll: the search through every project folder (for a conversation not in
    the repo's own) is remembered; one found nowhere is searched again after `RESCAN` seconds."""
    folder = project_dir(repo_path)
    first = folder / f"{sid}.jsonl"
    if first.is_file():
        return first
    key = (str(folder.parent), sid)
    at, found = _elsewhere.get(key, (None, None))
    if at is None or (not found.is_file() if found else time.monotonic() - at >= RESCAN):
        found = transcript(repo_path, sid)
        _elsewhere[key] = (time.monotonic(), found)
    return found


def entrypoint(path):
    """A transcript's `entrypoint` ("cli": interactive, "sdk-cli": headless) from its first lines, None when they
    have none (yet); cached: once found it stays while the file only grows."""
    try:
        st = os.stat(path)
        got = _kinds.get(path)
        if got and got[0] == st.st_ino and (st.st_size == got[1] or got[2] and st.st_size > got[1]):
            return got[2]
        kind = None
        with open(path, "rb") as f:
            for _ in range(HEAD_LINES):
                line = f.readline(LINE_MAX)
                if not line:
                    break
                if b'"entrypoint"' not in line:
                    continue
                try:
                    v = json.loads(line).get("entrypoint")
                except (ValueError, AttributeError, RecursionError):
                    continue
                if isinstance(v, str):
                    kind = v
                    break
    except OSError:
        return None
    _kinds[path] = (st.st_ino, st.st_size, kind)
    return kind


def forget_gone():
    """Drops what `entrypoint` remembers of files that are gone."""
    for path in [k for k in list(_kinds) if not os.path.exists(k)]:
        _kinds.pop(path, None)


def parse_ts(ts):
    """A transcript / stream-json `timestamp` (ISO 8601, UTC) as an aware datetime, or None."""
    try:
        t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def _local_day(ts):
    t = parse_ts(ts)
    return t.astimezone().date() if t else None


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
    """One entry of GET /api/term/panes: `termsess.status`, plus for a claude pane its prefs, `started` (while it
    runs) and the context meter; the Eureka pane (kind "eureka") gets `role: "eureka"`, `started` and the meter, no
    prefs (it has no model choice); a running one also `rules` (`termrestart.marker`)."""
    from . import termsess
    st = termsess.status(key, p)
    if st["kind"] == "eureka":
        st["role"] = "eureka"
    if st["kind"] in ("claude", "eureka"):
        if st["kind"] == "claude":
            st.update(termsess.prefs(key, p))
        if st["state"] == "running":
            st["started"] = termsess.started(key, p)
            try:                                      # the rules marker (stale / last restart): termrestart
                st["rules"] = __import__("ccbridge.termrestart", fromlist=["x"]).marker(key, p)
            except (OSError, ValueError):
                st["rules"] = None
        try:
            st.update(usage(rp, p))
        except (OSError, ValueError):
            st.update(context_tokens=None, tokens_today=0)
    return st
