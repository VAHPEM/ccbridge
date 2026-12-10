# -*- coding: utf-8 -*-
"""Token audit, step 1's reader: one Claude Code stream-json session -> its METADATA (`scan`), and a repo's sessions
of the last days (`sources`: its tasks' beacon run dirs and its ccbridge jobs' `stream.jsonl`).

Grown from the research's `measure.py`. Kept per session: the four token counters (the `result` event's usage, else
each assistant `message.id` once), turns, context per top-level turn (input + cache write + cache read), compactions,
idle gaps (top-level turns more than `GAP_S` apart: past the prompt cache's lifetime), the model, the MCP tools the
init event loaded, tool calls by name, each tool result's size in characters with its tool name, files named (Read's
`file_path`, paths in Bash reader commands) and files Read whole (no offset / limit). Paths are kept only inside the
repo or the session's own cwd (a worktree), made relative. NEVER kept: message text, prompts, tool input other than
those paths, tool output (only its length)."""
import collections
import datetime
import json
import os
import re
import time

from ccbridge import jobs, tasks

KEYS = (("input", "input_tokens"), ("cache_write", "cache_creation_input_tokens"),
        ("cache_read", "cache_read_input_tokens"), ("output", "output_tokens"))
NAME_TS = re.compile(r"(\d{8}-\d{6})")
READER = re.compile(r"(?:^|[\s;|&(])(cat|sed|head|tail|rg|grep|wc|nl|awk|less|bat)\b")
FILE = re.compile(r"(?<![\w/.~-])((?:[\w.~-]+/)*[\w-]+\.(?:py|md|js|ts|tsx|json|txt|sh|c|h|cc|cpp|rs|go|toml|yaml|"
                  r"yml|css|html|java|kt|swift|rb|lock))\b")
GAP_S = 300                    # the default prompt-cache lifetime
BIG_CTX = 150_000              # a turn above this counts in `over_150k`


def ts_of(s):
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def size_of(content):
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(c.get("text") or "") if isinstance(c, dict) else len(str(c)) for c in content)
    return len(json.dumps(content)) if content is not None else 0


def rel_path(p, roots):
    """`p` relative to the first root it lies in (a relative `p` is taken as relative to a root where it exists),
    else None: a path outside the repo is never kept."""
    if not isinstance(p, str) or not p or "\n" in p or len(p) > 400:
        return None
    if not os.path.isabs(p):
        p = os.path.normpath(p)
        if p.startswith(".."):
            return None
        return p if any(os.path.exists(os.path.join(r, p)) for r in roots) else None
    real = os.path.realpath(p)
    for r in roots:
        rr = os.path.realpath(r)
        if real == rr or real.startswith(rr + os.sep):
            return os.path.relpath(real, rr)
    return None


def _empty():
    return {"tot": dict.fromkeys([k for k, _ in KEYS], 0), "turns": 0, "ctx": [], "compactions": 0, "gaps": 0,
            "model": "", "mcp_tools": 0, "tools": collections.Counter(), "results": [],
            "named": collections.Counter(), "whole": collections.Counter()}


def scan(path, roots):
    """The metadata of one session file (see the module doc), or None when it is unreadable."""
    st, names, msgs, times, cwd = _empty(), {}, {}, [], None
    usage, turns = None, 0
    try:
        fh = open(path, "rb")
    except OSError:
        return None
    with fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            t = e.get("type")
            if t == "system" and e.get("subtype") == "init":
                st["model"] = str(e.get("model") or "")[:60]
                st["mcp_tools"] = sum(1 for n in e.get("tools") or [] if isinstance(n, str) and n.startswith("mcp__"))
                cwd = e.get("cwd") if isinstance(e.get("cwd"), str) else None
            elif t == "system" and e.get("subtype") == "compact_boundary":
                st["compactions"] += 1
            elif t == "result":
                usage = e.get("usage") if isinstance(e.get("usage"), dict) else usage
                turns = max(turns, e.get("num_turns") or 0) if isinstance(e.get("num_turns"), int) else turns
            elif t == "assistant":
                _assistant(e, st, names, msgs, times, roots + ([cwd] if cwd else []))
            elif t == "user":
                for c in (e.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        st["results"].append((size_of(c.get("content")), names.get(c.get("tool_use_id"), "?")))
    if usage:
        for k, s in KEYS:
            st["tot"][k] = int(usage.get(s) or 0)
    else:                                       # a killed session: its messages, each id once
        for u, _ in msgs.values():
            for k, s in KEYS:
                st["tot"][k] += int(u.get(s) or 0)
    st["ctx"] = [sum(int(u.get(s) or 0) for s in ("input_tokens", "cache_read_input_tokens",
                                                   "cache_creation_input_tokens")) for u, sub in msgs.values() if not sub]
    st["turns"] = turns or len(st["ctx"])
    times.sort()
    st["gaps"] = sum(1 for a, b in zip(times, times[1:]) if b - a > GAP_S)
    return st


def _assistant(e, st, names, msgs, times, roots):
    m = e.get("message") or {}
    sub = e.get("parent_tool_use_id") is not None
    if m.get("id") and isinstance(m.get("usage"), dict):
        msgs[m["id"]] = (m["usage"], sub)
    tt = ts_of(e.get("timestamp"))
    if tt and not sub:
        times.append(tt)
    for c in m.get("content") or []:
        if not (isinstance(c, dict) and c.get("type") == "tool_use"):
            continue
        name = str(c.get("name") or "?")[:80]
        st["tools"][name] += 1
        names[c.get("id")] = name
        inp = c.get("input") if isinstance(c.get("input"), dict) else {}
        if name == "Read":
            p = rel_path(inp.get("file_path"), roots)
            if p:
                st["named"][p] += 1
                if not inp.get("offset") and not inp.get("limit"):
                    st["whole"][p] += 1
        elif name == "Bash" and isinstance(inp.get("command"), str) and READER.search(inp["command"]):
            for f in set(FILE.findall(inp["command"])):
                p = rel_path(f, roots)
                if p:
                    st["named"][p] += 1


def _session_files(run, lo):
    d = os.path.join(run, "sessions")
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".jsonl"))
    except OSError:
        return []
    out = []
    for n in names:
        m = NAME_TS.search(n)
        try:
            when = time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S")) if m else os.path.getmtime(os.path.join(d, n))
        except (ValueError, OSError, OverflowError):
            continue
        if when >= lo:
            out.append(os.path.join(d, n))
    return out


def _same_repo(path, repo):
    try:
        return bool(path) and os.path.realpath(path) == os.path.realpath(repo)
    except (TypeError, ValueError):
        return False


def _inside(path, repo):
    if not isinstance(path, str) or not path:
        return False
    rr, p = os.path.realpath(repo), os.path.realpath(path)
    return p == rr or p.startswith(rr + os.sep)


def sources(repo, now, days=7, skip=()):
    """[(source id, kind "run" | "job", [session files], title: in memory only, never written)] of `repo` in the last `days`: its tasks' beacon run dirs
    (sessions by file-name time) and its plain ccbridge jobs (`claude` kind, cwd in the repo or in one of its
    tasks' worktrees, created in the window). `skip`: run / task / job ids left out (the audit's own work)."""
    lo, out, cwds = now - days * 86400, [], set()
    for t in tasks.all_tasks():
        d = t.data
        if not _same_repo(d.get("repo"), repo) or t.id in skip:
            continue
        if d.get("worktree") and isinstance(d.get("workdir"), str):
            cwds.add(os.path.realpath(d["workdir"]))
        run = d.get("beacon_run")
        if isinstance(run, str) and run and os.path.basename(run) not in skip:
            files = _session_files(run, lo)
            if files:
                out.append((os.path.basename(run), "run", files, str(d.get("title") or "")))
    for j in jobs.all_jobs():
        m = j.meta
        if m.get("kind") != "claude" or j.id in skip or m.get("token_audit"):
            continue
        cwd = m.get("cwd")
        if not (_inside(cwd, repo) or (isinstance(cwd, str) and os.path.realpath(cwd) in cwds)):
            continue
        made = ts_of(m.get("created")) or ts_of(m.get("created_ts")) or 0
        f = j.p("stream.jsonl")
        if made >= lo and f.is_file():
            out.append((j.id, "job", [str(f)], str(m.get("title") or "")))
    return out

