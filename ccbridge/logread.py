# -*- coding: utf-8 -*-
"""Reading the board's Log tab streams (read-only, bounded): "claude" (`ccbridge log`'s day files, logs.py) and
"mast" (Mast audit logs, only through the Mast plugin's `log_*` hooks: absent or broken -> one row says so) and "orch"
(messages between orchestrators, logorch.py).

Only tails are read: a page reads files backwards from a cursor, newest line first, at most `READ_MAX` bytes and
`FILES_MAX` files per request, and stops at `WINDOW` matching lines, numbered into pages of `PAGE` (filters first;
"claude" messages over `LONG_MAX` characters only counted, "hidden", unless asked; "claude" progress lines likewise,
"hidden_progress", `logwho`); a line longer than `LINE_MAX` is never parsed (one
"line too long" row stands for it). A cursor is `<file id>|<end offset>|<skip>`, a window's "start" adds `@<token>`
(the window's files and their ends at its first read, SNAP_KEEP kept in memory); the file id must be one of the
listing's own ids (never a path from the request), so no request reaches a file outside the stream's folders.
Lines logged under a renamed repo's old path show under its new one, split by their time (`claude_views`).
Today's line counts read at most `COUNT_MAX` bytes per index request (a bigger count is "n+")."""
import datetime
import itertools
import os
import stat
import threading
import time

from . import config, logs, logwho, tasks, termalias, termctx
from .logfile import LINE_MAX, _open, _size, count_lines, read_back  # noqa: F401  (logorch, tests)
from .logrow import FIELD_MAX, NO_MAST, mast_hook, parsed, text  # noqa: F401  (re-exported for the Mast plugin and logorch)

READ_MAX = 512 * 1024
CHUNK = 128 * 1024
FILES_MAX = 64
REPOS_MAX = 256           # repos of the "claude" stream in one index answer
SCAN_MAX = 4096           # entries of logs/ looked at for it
PAGE = 50                 # lines per page (numbered within a window)
WINDOW = 20 * PAGE        # matching lines one request counts at most: the pages it can number
LONG_MAX = 200            # a "claude" message longer than this (older than the writer's limit) is hidden unless asked
COUNT_MAX = 2 * 1024 * 1024
SPLIT_MAX = 8 * 1024 * 1024        # bytes of a day file read to see which of its stretches have lines
SPLIT_KEEP = 1024                  # day files whose stretches are remembered
_split = {}                        # day file -> (signature, `_stretches`' answer)
TTL = 10.0                # seconds a value derived from the task.json files is kept at most (`kept`)
_kept, _kept_lock = {}, threading.Lock()  # name -> (inputs' signature, made at (monotonic), value)
MSG_MAX = 4400            # a message is at most logs.MAX_MSG bytes plus its cut mark
STREAMS = ("claude", "mast", "orch")
SNAP_KEEP, _snaps, _snap_lock = 256, {}, threading.Lock()   # windows kept: token -> ((file id, end, skip), ...)


class BadRequest(ValueError):
    """A malformed stream, key or cursor: 400 / 404 (nothing read)."""


def page(files, cursor, parse, match, show_markers=True, budget=READ_MAX, number=1, hide=None):
    """Page `number` (PAGE lines) of a window of a stream: `files` = [(file id, path, keep)] newest first (`keep(row)` ->
    whether the line belongs to the stream's repo, row None: one too long to parse; None: all do), `cursor` = None or
    "<id>|<end>|<skip>" where the window starts, `parse(raw)` -> row dict, `match(row, raw)` -> bool, `hide(row)` ->
    None or why a matching line (a too-long marker too) is hidden, never paged: "progress" (counted in
    "hidden_progress") or else (counted in "hidden"). The window holds at most WINDOW matching lines, `budget` bytes and FILES_MAX files; filters apply before
    paging. -> {"lines", "older" (the next window's cursor + `@<token>`: the rest of this window's file order and ends,
    then the files listed after them; None at the stream's start), "start" (this window's own
    cursor + `@<token>`: pages 2..N sent with it read the same files to the same ends, whatever is logged meanwhile;
    an unknown token anchors only the first file), "read", "page", "pages",
    "total" (lines in the window), "hidden", "hidden_progress", "per_page"}."""
    ids, byid, tok, seq, anchor = [f[0] for f in files], {f[0]: f for f in files}, None, [], None
    head, at, tail = (cursor or "").rpartition("@")
    if at and "|" not in tail:                 # a token follows the skip flag; a file id may hold "@" (claude_views)
        cursor, tok = head, tail
        if not cursor or len(tok) != 16 or tok.strip("0123456789abcdef"):
            raise BadRequest("bad cursor")
    idx, end, skip = 0, None, False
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
    if idx < len(files):                       # anchor the window: lines logged after this read are not in it
        with _snap_lock:
            snap = _snaps.get(tok) if tok else None
        if snap is None or snap[0][0] != ids[idx]:
            snap = ((ids[idx], _size(files[idx][1]) if end is None else end, skip),) + tuple(
                (f[0], _size(f[1]) or 0, False) for f in files[idx + 1:idx + FILES_MAX + 1])
        tok = _keep(snap)                      # every file's end, in the order of this first read (review P8)
        seq = [(byid[f], e, s) for f, e, s in snap if f in byid]
        end, skip = seq[0][1], seq[0][2]
        anchor = f"{seq[0][0][0]}|{-1 if end is None else end}|{int(skip)}@{tok}"
    out, start, touched, older, total, hidden, j, lo = [], budget, 1, None, 0, 0, 0, (max(1, number) - 1) * PAGE
    progress = 0
    while j < len(seq):
        fid, path, keep = seq[j][0]
        if total >= WINDOW or budget < 2 * LINE_MAX:
            older = j
            break
        items, used, resume = read_back(path, end, min(budget, CHUNK), skip)
        budget -= used
        for (r_end, r_skip), raw in items:
            row = None
            if raw is None:
                if show_markers and (keep is None or keep(None)):
                    row = {"too_long": True, "file": fid}
            else:
                row = parse(raw)
                row = row if (keep is None or keep(row)) and match(row, raw) else None
            if row is not None:
                why = None if hide is None else hide(row)
                if why:
                    hidden += why != "progress"
                    progress += why == "progress"
                else:
                    if lo <= total < lo + PAGE:
                        out.append(row)
                    total += 1
            if total >= WINDOW:
                end, skip = r_end, r_skip
                break
        else:
            if resume is not None:
                end, skip = resume
                continue
            j += 1
            end, skip = (seq[j][1] if j < len(seq) else None), False
            touched += 1
            if j < len(seq) and touched > FILES_MAX:
                older = j
                break
    if older is not None:                      # the next window keeps this one's file order too (review P10)
        rest = ((seq[j][0][0], end, skip),) + tuple((f[0], e, s) for f, e, s in seq[j + 1:])
        have, after = {r[0] for r in rest}, ids.index(rest[-1][0]) + 1
        rest += tuple((f[0], _size(f[1]) or 0, False) for f in files[after:] if f[0] not in have)[:FILES_MAX + 1 - len(rest)]
        older = f"{rest[0][0]}|{-1 if end is None else end}|{int(skip)}@{_keep(rest)}"
    return {"lines": out, "older": older, "start": anchor, "read": start - budget, "page": max(1, number),
            "pages": max(1, -(-total // PAGE)), "total": total, "hidden": hidden, "hidden_progress": progress,
            "per_page": PAGE}


def _keep(snap):
    """Store a window's ((file id, end, skip), ...) -> its token (the snapshot's hash: same window, same token, so page
    1 polls keep their ETag); at most SNAP_KEEP kept, the oldest dropped."""
    tok = format(hash(snap) & (1 << 64) - 1, "016x")
    with _snap_lock:
        _snaps[tok] = _snaps.pop(tok, snap)
        if len(_snaps) > SNAP_KEEP:
            del _snaps[next(iter(_snaps))]
    return tok


def _sig(p):
    try:
        st = os.stat(p)
        return st.st_mtime_ns, st.st_size, st.st_ino, st.st_nlink      # links: Linux's file times move every 4-10 ms only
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
    return {"name": text(meta.get("name") or os.path.basename(repo) or key, 120), "repo": text(repo, 400), "path": repo, "dir": d}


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


def claude_row(raw, cache=None):
    """A Claude line's row; `kind` only when the line has one (older lines: none); with a `cache` (a page's, per
    request) `who` from `logwho.who` (the index and the stretch split read rows without: no dossier reads there)."""
    def build(rec):
        row = {"at": text(rec.get("at", ""), 64), "level": text(rec.get("level", ""), 16),
               "source": text(rec.get("source", ""), 80), "by": text(rec.get("by", ""), 120),
               "msg": text(rec.get("msg", ""), MSG_MAX)}
        if "kind" in rec:
            row["kind"] = text(rec.get("kind"), 16)
        if cache is not None:
            row["who"] = text(logwho.who(row["by"], cache), 120)
        return row
    return parsed(raw, build)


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
            hay = (mast_hook("log_match", r)[0] or "") if stream == "mast" else \
                f"{r.get('by', '')} {r.get('source', '')} {r.get('who', '')}".lower()
            if by not in hay:
                return False
        return not q or q in raw.decode("utf-8", "replace").lower()
    return match


def query(stream, key, cursor=None, level="", by="", q="", number=1, long=False, all_rows=False, thread="",
          notices=False):
    """Page `number` of the window at `cursor` of `stream` / `key` (newest first). `long`: include the "claude" lines
    whose message is over LONG_MAX characters (else counted in "hidden"; the files are only read). `all_rows`:
    include the "claude" progress lines (`logwho.progress`; else counted in "hidden_progress"). BadRequest for an
    unknown stream or key, a bad cursor or a page number out of 1..WINDOW / PAGE. "orch" pages conversations, and
    `thread` (only there) sends one of them whole, `notices` lists notice-only ones too (logorch.query)."""
    if not isinstance(number, int) or not 1 <= number <= WINDOW // PAGE:
        raise BadRequest("bad page")
    if thread and stream != "orch":
        raise BadRequest("bad thread")
    if stream == "claude":
        src = claude_views(key).get(key)
        if src is None:
            raise BadRequest("unknown repo")
        files = [(f, p, None) for f, p in claude_files(src["dir"])] if src["dir"] else src["files"]
        cache = {}
        parse = lambda raw: claude_row(raw, cache)  # noqa: E731  (one dossier read per task per request)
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
        return logorch.query(key, cursor, level, by, q, number=number, thread=thread, notices=notices)
    else:
        raise BadRequest("unknown stream")
    hide = None
    if stream == "claude" and not (long and all_rows):
        def hide(r):
            return ("long" if not long and (r.get("too_long") or len(r.get("msg") or "") > LONG_MAX) else
                    "progress" if not all_rows and logwho.progress(r) else None)
    out = page(files, cursor, parse, matcher(stream, level, by, q), show_markers=not (level or by or q),
               number=number, hide=hide)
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
