# -*- coding: utf-8 -*-
"""The run board's file reads (`webruns` builds runs.json from them): JSON files parsed once per (mtime_ns, size,
inode), never above `JSON_MAX` bytes, and graph.json reduced to what runs.json uses (counts, open questions, problem
statuses) before it is cached, so a big graph.json (evidence content) never stays in memory whole.

A file being rewritten (partial / malformed JSON), too big or not an object reads as missing (None)."""
import json
import os
import threading

from . import helper_quiet

JSON_MAX = 16 * 1024 * 1024    # bytes: a bigger task.json / meta.json / graph.json reads as missing (null counts)
TEXT_MAX = 200

_cache, _lock = {}, threading.Lock()     # path -> ((mtime_ns, size, inode), derived value); never a whole graph.json


def _list(v):
    return v if isinstance(v, list) else []


def _str(v):
    return v if isinstance(v, str) else ""


def _short(v):
    s = _str(v)
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX]


def read_json(path, derive=None):
    """derive(parsed JSON object of `path`) (the object itself without `derive`), the same object again while
    (mtime_ns, size, inode) hold; None when missing, unreadable, partial, bigger than JSON_MAX or not an object. Only
    the derived value is cached. Two requests at once may both parse a changed file: harmless, the entry is replaced
    whole and its key is of the bytes it was made from."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _lock:
        hit = _cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    if st.st_size > JSON_MAX:
        return None
    raw = None
    try:
        with open(path, "rb") as fh:
            st = os.fstat(fh.fileno())       # the key of the bytes read, even when the file was replaced since
            key = (st.st_mtime_ns, st.st_size, st.st_ino)
            raw = fh.read(JSON_MAX + 1)
            if len(raw) > JSON_MAX:          # grew past the cap since the stat
                return None
            data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):      # partial, garbled, or nested past the parser's depth
        data = None
    del raw
    if not isinstance(data, dict):
        return None              # a half-written file is not cached: the next request reads it again
    val = derive(data) if derive else data
    with _lock:
        _cache[path] = (key, val)
    return val


def read_pid(path):
    """The pid in a `runner.pid`, cached like `read_json`; None when missing, empty or garbled (then read again)."""
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        with _lock:
            hit = _cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        with open(path) as fh:
            st = os.fstat(fh.fileno())
            pid = int(fh.read(64).strip() or 0) or None
    except (OSError, ValueError):
        return None
    if pid:
        with _lock:
            _cache[path] = ((st.st_mtime_ns, st.st_size, st.st_ino), pid)
    return pid


def forget(dirs):
    """Drops what is cached of the files directly in one of `dirs` (a deleted run, task or job)."""
    dirs = set(dirs)
    with _lock:
        for p in [p for p in _cache if os.path.dirname(p) in dirs] if dirs else ():
            del _cache[p]


def problems(g):
    """The checklist problems of a graph.json dict ([] without one)."""
    if not isinstance(g, dict):
        return []
    return [n for n in _list(g.get("nodes")) if isinstance(n, dict) and n.get("kind") == "problem"]


def graph_counts(g):
    """{done, total, q, v, p} from a graph.json dict (Contract A), all None without one."""
    if not isinstance(g, dict) or not isinstance(g.get("nodes"), list):
        return dict.fromkeys(("done", "total", "q", "v", "p"))
    probs = problems(g)
    qs = g.get("questions")
    return {"done": sum(1 for n in probs if n.get("status") == "done"), "total": len(probs),
            "q": len(qs) if isinstance(qs, list) else None,
            "v": sum(1 for n in probs if n.get("status") == "pending_verification"),
            "p": sum(1 for n in probs if n.get("status") == "proposed")}


def slim_graph(g):
    """The part of a graph.json dict runs.json uses, same shape: problem nodes (id, kind, status, title; `handed_in`: when
    its last candidate came, None when no event says) and open questions (id, node, question), texts cut to TEXT_MAX;
    `nodes` / `questions` keep "not a list" as None.
    `last`: `helper_quiet.last_record`. `hand`: [node, when] of what a person opened or decided in beacon itself."""
    nodes = g.get("nodes")
    qs = g.get("questions")
    came, hand = {}, []
    for e in _list(g.get("events")):
        if isinstance(e, dict) and e.get("actor") == "human" and e.get("op") in ("reopen", "verify") and helper_quiet._ts(e.get("ts")):
            hand.append([_short(e.get("node")), helper_quiet._ts(e["ts"])])
        if isinstance(e, dict) and e.get("op") == "propose_done" and helper_quiet._ts(e.get("ts")):
            node = _str(e.get("node"))
            came[node] = max(came.get(node, 0.0), helper_quiet._ts(e["ts"]))
    return {"nodes": [{"id": _short(n.get("id")), "kind": "problem", "status": _short(n.get("status")),
                       "title": _short(n.get("title")), "handed_in": came.get(_str(n.get("id")))}
                      for n in problems(g)] if isinstance(nodes, list) else None,
            "questions": [{"id": q.get("id") if isinstance(q.get("id"), (int, str)) else None,
                           "node": _short(q.get("node")), "question": _short(q.get("question"))}
                          for q in qs if isinstance(q, dict)] if isinstance(qs, list) else None,
            "last": helper_quiet.last_record(g), "hand": hand}


def read_graph(path):
    """slim_graph of <run>/graph.json, cached; None when missing / too big / malformed."""
    return read_json(path, slim_graph)
