# -*- coding: utf-8 -*-
"""Reading the board's Log tab streams (read-only, bounded): "claude" (`ccbridge log`'s day files, logs.py) and
"mast" (the Mast audit logs of `--mast` tasks and a standalone `~/.mast/audit`, logmast.py).

Only tails are read: a page reads files backwards from a cursor, newest line first, at most `READ_MAX` bytes and
`FILES_MAX` files per request, and stops at `PAGE` lines; a line longer than `LINE_MAX` is never parsed (one
"line too long" row stands for it). A cursor is `<file id>|<end offset>|<skip>`; the file id must be one of the
listing's own ids (never a path from the request), so no request reaches a file outside the stream's folders.
Today's line counts read at most `COUNT_MAX` bytes per index request (a bigger count is "n+")."""
import datetime
import itertools
import os
import stat

from . import logmast, logs, tasks, termctx

READ_MAX = 512 * 1024
CHUNK = 128 * 1024
LINE_MAX = 64 * 1024
FILES_MAX = 64
REPOS_MAX = 256           # repos of the "claude" stream in one index answer
SCAN_MAX = 4096           # entries of logs/ looked at for it
PAGE = 200
COUNT_MAX = 2 * 1024 * 1024
FIELD_MAX = 300
MSG_MAX = 4400            # a message is at most logs.MAX_MSG bytes plus its cut mark
STREAMS = ("claude", "mast")


class BadRequest(ValueError):
    """A malformed stream, key or cursor: 400 / 404 (nothing read)."""


def _open(path):
    """A regular file, never through a symlink -> fd, or None."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    return fd


def read_back(path, end, budget, skip=False):
    """Lines of `path` before byte `end` (None: the file's end), newest first, reading at most `budget` bytes.
    -> (items, used, resume): items are (resume, raw), raw None for a line longer than LINE_MAX or the budget (shown
    once: `skip` then passes over the rest of it); an item's resume = (end, skip) for the lines older than it; the
    returned resume continues after the last item, None when the file's first line was reached."""
    fd = _open(path)
    if fd is None:
        return [], 0, None
    try:
        size = os.fstat(fd).st_size
        end = size if end is None else max(0, min(int(end), size))
        start = max(0, end - budget)
        data = os.pread(fd, end - start, start) if end > start else b""
    finally:
        os.close(fd)
    used = len(data)
    if skip:                                   # inside a long line already shown: back to the newline before it
        i = data.rfind(b"\n")
        if i < 0:
            return [], used, ((start, True) if start > 0 else None)
        return [], used, (start + i, False)
    segs = data.split(b"\n")
    if segs and segs[-1] == b"":
        segs.pop()
    resume, pos = None, start
    if start > 0:
        if len(segs) < 2:                      # no line starts inside the chunk: one longer than the budget
            return [((start, True), None)], used, (start, True)
        first = segs.pop(0)                    # maybe cut at `start`: read whole by the next call
        resume, pos = (start + len(first), False), start + len(first) + 1
    offs = []
    for seg in segs:
        offs.append(pos)
        pos += len(seg) + 1
    items = [((o, False), None if len(seg) > LINE_MAX else seg)
             for o, seg in zip(reversed(offs), reversed(segs)) if seg.strip()]
    return items, used, resume


def count_lines(path, budget):
    """-> (newlines in the last `budget` bytes, whether the file is bigger, bytes read)."""
    fd = _open(path)
    if fd is None:
        return 0, False, 0
    try:
        size = os.fstat(fd).st_size
        n = min(size, max(0, budget))
        data = os.pread(fd, n, size - n) if n else b""
    finally:
        os.close(fd)
    return data.count(b"\n"), size > n, n


def page(files, cursor, parse, match, show_markers=True):
    """One page of a stream: `files` = [(file id, path)] newest first (at most FILES_MAX), `cursor` = None or
    "<id>|<end>|<skip>", `parse(raw)` -> row dict, `match(row, raw)` -> bool. -> {"lines", "older", "read"}."""
    ids = [f for f, _ in files]
    if cursor:
        try:
            fid, end_s, skip_s = cursor.rsplit("|", 2)
            end, skip = int(end_s), skip_s == "1"
            if end < -1 or skip_s not in ("0", "1"):
                raise ValueError
            idx = ids.index(fid)
        except ValueError:
            raise BadRequest("bad cursor")
        end = None if end == -1 else end
    else:
        idx, end, skip = 0, None, False
    out, budget, touched, older = [], READ_MAX, 1, None
    while idx < len(files):
        if len(out) >= PAGE or budget < 2 * LINE_MAX:
            older = f"{ids[idx]}|{-1 if end is None else end}|{int(skip)}"
            break
        items, used, resume = read_back(files[idx][1], end, min(budget, CHUNK), skip)
        budget -= used
        full = False
        for (r_end, r_skip), raw in items:
            if raw is None:
                if show_markers:
                    out.append({"too_long": True, "file": ids[idx]})
            else:
                row = parse(raw)
                if match(row, raw):
                    out.append(row)
            if len(out) >= PAGE:
                end, skip, full = r_end, r_skip, True
                break
        if full:
            continue
        if resume is not None:
            end, skip = resume
            continue
        idx, end, skip = idx + 1, None, False
        touched += 1
        if idx < len(files) and touched > FILES_MAX:
            older = f"{ids[idx]}|-1|0"
            break
    return {"lines": out, "older": older, "read": READ_MAX - budget}


text = logmast.text


def claude_repo(key):
    """-> {"name", "repo", "dir"} of one repo folder of the "claude" stream (never a symlink), or None. Opened by its
    key, never through the index's capped listing: no number of other folders hides a repo's page."""
    if not logs.KEY_RE.fullmatch(key or ""):
        return None
    d = os.path.join(logs.root(), key)
    try:
        if not stat.S_ISDIR(os.lstat(d).st_mode):
            return None
    except OSError:
        return None
    meta = logs.jobs.read_json(os.path.join(d, "repo.json"), {})
    meta = meta if isinstance(meta, dict) else {}
    repo = meta.get("repo") if isinstance(meta.get("repo"), str) else ""
    return {"name": text(meta.get("name") or os.path.basename(repo) or key, 120), "repo": text(repo, 400), "dir": d}


def known_keys():
    """Keys of the repos ccbridge knows (tasks', the Terminal's): `ccbridge log --repo` cannot add to them."""
    paths = [t.data.get("repo") for t in tasks.all_tasks()] + termctx.known_repos()
    return {logs.repo_key(p) for p in paths if isinstance(p, str) and p and "\0" not in p}


def claude_repos():
    """-> {repo key: claude_repo()} for the index, at most REPOS_MAX: the known repos first, then the other folders by
    latest write (at most SCAN_MAX entries looked at). `ccbridge log --repo` takes any folder, so a worker can make
    many: they only ever compete with each other."""
    today, ranked, known = f"{datetime.date.today().isoformat()}.jsonl", [], known_keys()

    def mtime(key):
        for p in (os.path.join(logs.root(), key, today), os.path.join(logs.root(), key)):
            try:
                return os.lstat(p).st_mtime
            except OSError:
                continue
        return 0.0
    try:
        with os.scandir(logs.root()) as it:
            others = [e.name for e in itertools.islice(it, SCAN_MAX) if logs.KEY_RE.fullmatch(e.name)
                      and e.name not in known]
    except OSError:
        return {}
    for group in (known, others):
        ranked += sorted(group, key=lambda k: (-mtime(k), k))
    out = {}
    for key in ranked:
        src = claude_repo(key)
        if src is not None:
            out[key] = src
            if len(out) >= REPOS_MAX:
                break
    return out


def claude_files(d):
    """-> [(file id = day file name, path)] newest first, at most FILES_MAX."""
    try:
        names = [e.name for e in os.scandir(d) if logs.DAY_RE.fullmatch(e.name) and e.is_file(follow_symlinks=False)]
    except OSError:
        return []
    return [(n, os.path.join(d, n)) for n in sorted(names, reverse=True)[:FILES_MAX]]


def claude_row(raw):
    return logmast.parsed(raw, lambda rec: {
        "at": text(rec.get("at", ""), 64), "level": text(rec.get("level", ""), 16),
        "source": text(rec.get("source", ""), 80), "by": text(rec.get("by", ""), 120),
        "msg": text(rec.get("msg", ""), MSG_MAX)})


def matcher(stream, level="", by="", q=""):
    level, by, q = (level or "").lower(), (by or "").lower(), (q or "").lower()

    def match(r, raw):
        if r.get("bad"):
            return not (level or by) and (not q or q in raw.decode("utf-8", "replace").lower())
        if level and r.get("level", "").lower() != level:
            return False
        if by:
            hay = logmast.match_text(r) if stream == "mast" else f"{r.get('by', '')} {r.get('source', '')}".lower()
            if by not in hay:
                return False
        return not q or q in raw.decode("utf-8", "replace").lower()
    return match


def query(stream, key, cursor=None, level="", by="", q=""):
    """One page of `stream` / `key` (newest first). BadRequest for an unknown stream or key or a bad cursor."""
    if stream == "claude":
        src = claude_repo(key)
        if src is None:
            raise BadRequest("unknown repo")
        files, parse = claude_files(src["dir"]), claude_row
    elif stream == "mast":
        src = logmast.sources().get(key)
        if src is None:
            raise BadRequest("unknown repo")
        files, parse = [(f, p) for f, p, _m in src["files"][:FILES_MAX]], logmast.row
    else:
        raise BadRequest("unknown stream")
    out = page(files, cursor, parse, matcher(stream, level, by, q), show_markers=not (level or by or q))
    out.update(stream=stream, key=key, name=src["name"])
    return out


def index():
    """-> {"streams": [{"id", "name", "repos": [{"key", "name", "today", "more"}]}], "page"}: today's line counts read
    at most COUNT_MAX bytes in all (a count that did not fit says "more")."""
    budget, today = [COUNT_MAX], datetime.date.today()

    def count(paths):
        n, more = 0, False
        for p in paths:
            c, bigger, used = count_lines(p, budget[0])
            budget[0] -= used
            n, more = n + c, more or bigger
        return n, more
    mine = []
    for key, src in claude_repos().items():
        n, more = count([os.path.join(src["dir"], f"{today.isoformat()}.jsonl")])
        mine.append({"key": key, "name": src["name"], "today": n, "more": more})
    masts = []
    for key, src in sorted(logmast.sources().items()):
        fresh = [p for _f, p, m in src["files"][:FILES_MAX] if datetime.date.fromtimestamp(m) == today]
        n, more = count(fresh)
        masts.append({"key": key, "name": src["name"], "today": n, "more": more})
    return {"streams": [{"id": "claude", "name": "Claude", "repos": mine},
                        {"id": "mast", "name": "Mast", "repos": masts}], "page": PAGE}
