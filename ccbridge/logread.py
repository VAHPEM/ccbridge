# -*- coding: utf-8 -*-
"""Reading the board's Log tab streams (read-only, bounded): "claude" (`ccbridge log`'s day files, logs.py) and
"mast" (Mast audit logs, only through the Mast plugin's `log_*` hooks: absent or broken -> one row says so) and "orch"
(messages between orchestrators, logorch.py).

Only tails are read: a page reads files backwards from a cursor, newest line first, at most `READ_MAX` bytes and
`FILES_MAX` files per request, and stops at `PAGE` lines; a line longer than `LINE_MAX` is never parsed (one
"line too long" row stands for it). A cursor is `<file id>|<end offset>|<skip>`; the file id must be one of the
listing's own ids (never a path from the request), so no request reaches a file outside the stream's folders.
Lines logged under a renamed repo's old path show under its new one, split by their time (`claude_views`).
Today's line counts read at most `COUNT_MAX` bytes per index request (a bigger count is "n+")."""
import datetime
import itertools
import os
import stat
import threading
import time

from . import config, logs, tasks, termalias, termctx
from .logrow import FIELD_MAX, NO_MAST, mast_hook, parsed, text  # noqa: F401  (re-exported for the Mast plugin and logorch)

READ_MAX = 512 * 1024
CHUNK = 128 * 1024
LINE_MAX = 64 * 1024
FILES_MAX = 64
REPOS_MAX = 256           # repos of the "claude" stream in one index answer
SCAN_MAX = 4096           # entries of logs/ looked at for it
PAGE = 200
COUNT_MAX = 2 * 1024 * 1024
SPLIT_MAX = 8 * 1024 * 1024        # bytes of a day file read to see which of its stretches have lines
SPLIT_KEEP = 1024                  # day files whose stretches are remembered
_split = {}                        # day file -> (signature, `_stretches`' answer)
TTL = 10.0                # seconds a value derived from the task.json files is kept at most (`kept`)
_kept, _kept_lock = {}, threading.Lock()  # name -> (inputs' signature, made at (monotonic), value)
MSG_MAX = 4400            # a message is at most logs.MAX_MSG bytes plus its cut mark
STREAMS = ("claude", "mast", "orch")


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


def page(files, cursor, parse, match, show_markers=True, budget=READ_MAX):
    """One page of a stream: `files` = [(file id, path, keep)] newest first (`keep(row)` -> whether the line belongs to
    the page, row None: one too long to parse; None: all do), `cursor` = None or "<id>|<end>|<skip>", `parse(raw)` -> row dict, `match(row, raw)` ->
    bool; at most `budget` bytes read. -> {"lines", "older", "read"}."""
    ids = [f[0] for f in files]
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
    out, start, touched, older = [], budget, 1, None
    while idx < len(files):
        if len(out) >= PAGE or budget < 2 * LINE_MAX:
            older = f"{ids[idx]}|{-1 if end is None else end}|{int(skip)}"
            break
        items, used, resume = read_back(files[idx][1], end, min(budget, CHUNK), skip)
        budget -= used
        full, keep = False, files[idx][2]
        for (r_end, r_skip), raw in items:
            if raw is None:
                if show_markers and (keep is None or keep(None)):
                    out.append({"too_long": True, "file": ids[idx]})
            else:
                row = parse(raw)
                if (keep is None or keep(row)) and match(row, raw):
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
    return {"lines": out, "older": older, "read": start - budget}


def _sig(p):
    try:
        st = os.stat(p)
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def kept(name, build):
    """`build()` (its value is never changed by a caller), made again when a task came or went (the tasks folder's
    mtime), when the Terminal's repos.json, sessions.json or renames.json changed, or after TTL seconds."""
    term = config.home() / "term"
    sig = (str(config.home()), _sig(config.tasks_dir()),
           *(_sig(term / n) for n in ("repos.json", "sessions.json", "renames.json")))
    now = time.monotonic()
    hit = _kept.get(name)
    if hit is not None and hit[0] == sig and 0 <= now - hit[1] < TTL:
        return hit[2]
    value = build()                                       # signature taken first: a change during the build shows next time
    with _kept_lock:
        _kept[name] = (sig, now, value)
    return value


def claude_repo(key):
    """-> {"name", "repo", "path" (`repo` uncut), "dir"} of one repo folder of the "claude" stream (never a symlink), or None. Opened by its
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
    return {"name": text(meta.get("name") or os.path.basename(repo) or key, 120), "repo": text(repo, 400), "path": repo,
            "dir": d}


def known_keys():
    """Keys of the repos ccbridge knows (tasks', the Terminal's; `ccbridge log --repo` cannot add to them), `kept`."""
    def build():
        paths = [t.data.get("repo") for t in tasks.all_tasks()] + termctx.known_repos()
        return frozenset(logs.repo_key(p) for p in paths if isinstance(p, str) and p and "\0" not in p)
    return kept("known_keys", build)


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
    return parsed(raw, lambda rec: {
        "at": text(rec.get("at", ""), 64), "level": text(rec.get("level", ""), 16),
        "source": text(rec.get("source", ""), 80), "by": text(rec.get("by", ""), 120),
        "msg": text(rec.get("msg", ""), MSG_MAX)})


def _time(row):
    at = termctx.parse_ts(row.get("at"))
    return at.timestamp() if at else None


def _span(path):
    """The times of a day file's first and last line; its mtime for a line without one."""
    fd = _open(path)
    if fd is None:
        return 0.0, 0.0
    with os.fdopen(fd, "rb") as f:
        head, mtime = f.read(LINE_MAX).split(b"\n", 1)[0], os.fstat(f.fileno()).st_mtime
    tail = read_back(path, None, LINE_MAX)[0]
    last = (_time(claude_row(tail[0][1])) if tail and tail[0][1] is not None else None) or mtime
    return min(_time(claude_row(head)) or last, last), last


def _stretches(path, p, renames):
    """`termalias.stretches` of the day file `p` logged as `path`, as [(index, start, its last line's time, place)]
    without those that have no line (between two repos of one path: nobody's), and what `keeper` needs. Cached."""
    try:
        st = os.stat(p)
    except OSError:
        return [], [], 0.0
    sig = (path, st.st_mtime_ns, st.st_size, repr(renames))
    hit = _split.get(p)
    if hit and hit[0] == sig:
        return hit[1]
    first, last = _span(p)
    found, ends = termalias.stretches(path, first, last, renames), {}
    if len(found) > 1:
        items, _, rest = read_back(p, None, SPLIT_MAX)
        for _, raw in items:
            if raw is not None:
                at = _time(claude_row(raw)) or last
                i = termalias.stretch_of(path, at, found, renames)
                ends[i] = max(at, ends.get(i, at))
        if rest:                                               # a bigger file: the older ones are taken to have lines
            ends = {**{i: s[1] for i, s in enumerate(found)}, **ends}
    used = [(i, s[0], ends.get(i, s[1]), s[2]) for i, s in enumerate(found) if i in ends or not ends]
    if len(_split) >= SPLIT_KEEP:
        _split.clear()
    _split[p] = (sig, (used, found, last))
    return _split[p][1]


def claude_views(key=None):
    """The "claude" stream by where the repos are now (`termalias`) -> {repo key: {"name", "dir", "files"}}. `dir`: the
    repo's folder when all of it, and nothing else, is the repo's. Else None, and `files` = [(file id, path, keep)] newest
    first: the parts of the folders that are. `key`: for that repo's page."""
    renames = termalias.renames()
    if key is not None and not renames:
        raw = {key: claude_repo(key)}
    else:
        raw = claude_repos()
        for k in [key] + [logs.repo_key(o) for r in renames for o in r[0]]:
            if k is not None and k not in raw:
                raw[k] = claude_repo(k)
    out, at = {}, {}                           # at: repo key -> its path
    parts = {}                                 # repo key -> [(day, its last line, own folder, start, file id, path, keep)]

    def keeper(path, found, i, last, newest):
        """A line is in one stretch; one too long to parse (row None) shows once per repo, in its newest stretch."""
        def keep(row):
            if row is None:
                return newest
            return termalias.stretch_of(path, _time(row) or last, found, renames) == i
        return keep

    def split(k, path, day, p):
        """Adds the parts of the day file `p` of the repo folder `k`, logged as `path`."""
        used, found, last = _stretches(path, p, renames)
        for i, start, end, home in used:
            hk = logs.repo_key(home)
            at[hk] = home
            out.setdefault(hk, {"name": text(os.path.basename(home), 120), "dir": None, "files": []})
            fid = (day if hk == k else f"{k}/{day}") + (f"@{start}" if i else "")           # a cursor names its part
            parts.setdefault(hk, []).append((day, int(end), hk == k, start, fid, p,
                                             keeper(path, found, i, last, all(u[0] <= i or u[3] != home for u in used))
                                             if len(found) > 1 else None))
    for k, src in raw.items():
        if src is None:
            continue
        path = src["path"]
        if not termalias.touched(path, renames):
            out[k] = {"name": src["name"], "dir": src["dir"], "files": []}
            continue
        files = claude_files(src["dir"])
        if not files and os.path.isdir(path):
            out.setdefault(k, {"name": src["name"], "dir": None, "files": []})
        for day, p in files:
            split(k, path, day, p)
    for k in [k for k in parts if out[k]["dir"]]:              # the repo's own folder and the parts logged under an old path
        for day, p in claude_files(out[k]["dir"]):
            split(k, raw[k]["path"] or at[k], day, p)
        out[k]["dir"] = None
    for k, found in parts.items():
        out[k]["files"] = [f[4:] for f in sorted(found, key=lambda f: f[:4], reverse=True)]
    return out


def matcher(stream, level="", by="", q=""):
    level, by, q = (level or "").lower(), (by or "").lower(), (q or "").lower()

    def match(r, raw):
        if r.get("bad"):
            return not (level or by) and (not q or q in raw.decode("utf-8", "replace").lower())
        if level and r.get("level", "").lower() != level:
            return False
        if by:
            hay = (mast_hook("log_match", r)[0] or "") if stream == "mast" else f"{r.get('by', '')} {r.get('source', '')}".lower()
            if by not in hay:
                return False
        return not q or q in raw.decode("utf-8", "replace").lower()
    return match


def query(stream, key, cursor=None, level="", by="", q=""):
    """One page of `stream` / `key` (newest first). BadRequest for an unknown stream or key or a bad cursor."""
    if stream == "claude":
        src = claude_views(key).get(key)
        if src is None:
            raise BadRequest("unknown repo")
        files = [(f, p, None) for f, p in claude_files(src["dir"])] if src["dir"] else src["files"]
        parse = claude_row
    elif stream == "mast":
        srcs, why = mast_hook("log_sources")
        if srcs is None:                  # one row says so; nothing of the audit logs is read or shown
            return {"lines": [{"bad": True, "text": f"{NO_MAST}: {text(why)}"}], "older": None, "read": 0,
                    "stream": stream, "key": key, "name": NO_MAST}
        src = srcs.get(key)
        if src is None:
            raise BadRequest("unknown repo")
        files = [(f, p, None) for f, p, _m in src["files"][:FILES_MAX]]
        parse = lambda raw: mast_hook("log_row", raw)[0] or {"bad": True, "text": NO_MAST}  # noqa: E731
    elif stream == "orch":
        from . import logorch                  # here: logorch reads through this module
        return logorch.query(key, cursor, level, by, q)
    else:
        raise BadRequest("unknown stream")
    out = page(files, cursor, parse, matcher(stream, level, by, q), show_markers=not (level or by or q))
    out.update(stream=stream, key=key, name=src["name"])
    return out


def index():
    """-> {"streams": [{"id", "name", "repos": [{"key", "name", "today", "more"}]}], "page"}: today's line counts read
    at most COUNT_MAX bytes in all (a count that did not fit says "more")."""
    budget, today = [COUNT_MAX], datetime.date.today()

    def count(files):
        n, more = 0, False
        for p, keep in files:
            if keep is None:
                c, bigger, used = count_lines(p, budget[0])
            else:
                items, used, rest = read_back(p, None, budget[0])
                c, bigger = sum(raw is not None and keep(claude_row(raw)) for _, raw in items), rest is not None
            budget[0] -= used
            n, more = n + c, more or bigger
        return n, more
    mine = []
    day = f"{today.isoformat()}.jsonl"
    for key, src in claude_views().items():
        n, more = count([(os.path.join(src["dir"], day), None)] if src["dir"] else
                        [(p, keep) for _f, p, keep in src["files"] if os.path.basename(p) == day])
        mine.append({"key": key, "name": src["name"], "today": n, "more": more})
    srcs = mast_hook("log_sources")[0]
    masts = [] if srcs is not None else [{"key": "mast-unavailable", "name": NO_MAST, "today": 0, "more": False}]
    for key, src in sorted((srcs or {}).items()):
        fresh = [(p, None) for _f, p, m in src["files"][:FILES_MAX] if datetime.date.fromtimestamp(m) == today]
        n, more = count(fresh)
        masts.append({"key": key, "name": src["name"], "today": n, "more": more})
    from . import logorch
    return {"streams": [{"id": "claude", "name": "Claude", "repos": mine},
                        {"id": "mast", "name": "Mast", "repos": masts}, logorch.index_entry()], "page": PAGE}
