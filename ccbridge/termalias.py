# -*- coding: utf-8 -*-
"""Which repo a run belongs to after `ccbridge repo rename` (README "New repository"): the run board shows the runs, plans,
goals, interactive usage and log lines recorded under a renamed repo's old path under its new one. Dossiers, run dirs and
logs are never rewritten.

The record is `~/.ccbridge/term/renames.json` {"renames": [{"old", "new", "ts", "aliases", "since"}]}, oldest first, times
in epoch seconds, written only by `termrename` (under the start lock and the registry lock): `record` right after a
successful move, `settle` before the next rename begins. `aliases`: the folder's other stored spellings. `since`: when the
renamed repo began at `old` (`_since`; 0: not known). What the record lacks comes from:
- `rename_status.json`: a "renamed" status whose time (`at`, else `ts`) the record has not (an interrupt, a full disk, an
  older version), and a "renaming" one whose process died after the move (`_died_moved`); the next rename saves them;
- `rename.log`'s `ok OLD -> NEW` lines, only while there is no record: local times without an offset (they shift with the
  Mac's timezone), so a status' time goes before a line's and the first rename copies them into the record.
A failed or partial rename is in none of them.

Time-aware: a rename moves only what was created in [since, ts), so a new repo at the old path, and one deleted there
before, keep their own runs; the renames are applied in order, so chains end at the last name and a rename back works.
Reading creates nothing and never raises. Standard library only."""
import contextlib
import ctypes
import json
import math
import os
import re
import struct
import sys
import threading
import time

from . import config
from .webread import read_json

LOG_MAX = 16 * 1024 * 1024
STAMP = r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) "
# a rename keeps the parent folder; the new name is kebab-case (`termrepos.check_name`)
LOG_OK = re.compile(STAMP + r"ok ((/(?:.*?/)?)[^/]+?) -> (\3[a-z0-9-]+)(?: \(kept: .*)?")
# the two lines of a finished delete (`termdelete`)
LOG_GONE = re.compile(STAMP + r"(?:ok (/.+?) -> .*|finished a dead delete \(pid .*?\) of (/.+) \(pane state: .*)")
ZONES = 27 * 3600                        # two local times of one moment differ at most this much
COARSE = 5                               # a folder born this close to a log line's time may be younger than the rename
START_MAX = 256 * 1024                   # bytes of a transcript read for its first timestamp
_lock = threading.Lock()
_log_cache = {}                          # path -> ((mtime_ns, size), rows)
_starts = {}                             # transcript path -> (its first timestamp, its first cwd)


def record_path():
    return config.home() / "term" / "renames.json"


def _ts(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _abs(p):
    return isinstance(p, str) and os.path.isabs(p) and "\0" not in p


def _rows(doc):
    """[(old paths, new path, time, since or None)] of a renames.json dict; entries of another shape are skipped."""
    out = []
    rows = doc.get("renames")
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        old, new, ts, more = r.get("old"), r.get("new"), _ts(r.get("ts")), r.get("aliases")
        if _abs(old) and _abs(new) and ts:
            olds = [old] + [a for a in (more if isinstance(more, list) else []) if _abs(a)]
            out.append((tuple(dict.fromkeys(os.path.normpath(p) for p in olds)), new, ts, _ts(r.get("since"))))
    return out


def _died_moved(r):
    """A "renaming" status written right before the move (it has the folder's `inode`: the device number may change with
    a reboot) whose process died once the folder was at the new path. Rolled back or never moved: it is not there."""
    from . import termguard
    there = termguard.ident(r["path"]) if r.get("inode") else None
    return there is not None and there[1] == r["inode"] and not termguard.owner_alive(r)


def under_way():
    """The "renaming" entries whose process lives. When it dies `renames` may have one more, and no file has changed."""
    from . import termguard
    doc = read_json(str(config.home() / "term" / "rename_status.json"))
    return [r for r in doc.values() if isinstance(r, dict) and r.get("state") == "renaming" and termguard.owner_alive(r)] if isinstance(doc, dict) else []


def _status_rows(doc):
    """The same rows from rename_status.json: the last successful rename of each repo."""
    out = []
    for r in doc.values():
        if (isinstance(r, dict) and r.get("state") in ("renamed", "renaming") and _abs(r.get("old_path"))
                and _abs(r.get("path")) and (r["state"] == "renamed" or _died_moved(r))):
            out += _rows({"renames": [{"old": r["old_path"], "new": r["path"], "ts": _ts(r.get("at")) or _ts(r.get("ts")),
                                       "aliases": r.get("aliases")}]})
    return sorted(out, key=lambda r: r[2])


def _log_lines(name, pattern):
    """[(groups after the time, unix time)] of the log's lines that match `pattern`, cached by (mtime, size, timezone)."""
    path = str(config.home() / "term" / name)
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size, time.tzname)
        with _lock:
            hit = _log_cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            text = f.read(LOG_MAX)
    except OSError:
        return []
    out = []
    for line in text.split("\n"):
        m = pattern.fullmatch(line)
        if m:
            try:
                out.append((m.groups()[1:], time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))))
            except (ValueError, OverflowError):
                continue
    with _lock:
        _log_cache[path] = (key, out)
    return out


def _from_log(status):
    """-> (rows of `rename.log`, the times among them that are only a log line's). A line's rename that `status` has too
    gets its time there; the log's order holds whatever the local times say."""
    rows = [[(g[0],), g[2], ts, False] for g, ts in _log_lines("rename.log", LOG_OK)]
    for olds, new, ts, _ in status:                         # a status is the last such rename
        hit = next((r for r in reversed(rows) if (r[0][0], r[1]) == (olds[0], new)), None)
        if hit and abs(hit[2] - ts) <= ZONES:
            hit[:] = [olds, new, ts, True]
    low, top = 0.0, time.time()
    for r in rows:
        low = r[2] = r[2] if r[3] else max(r[2], low)
    for r in reversed(rows):
        top = r[2] = r[2] if r[3] else min(r[2], top)
    exact = {r[2] for r in rows if r[3]}
    return [(olds, new, ts, None) for olds, new, ts, _ in rows], {r[2] for r in rows} - exact


def _tail(p, roots):
    """`p`'s part below the first of `roots` it is or lies in ("" for the root itself); None when in none."""
    return next((p[len(o):] for o in roots if p == o or p.startswith(o + os.sep)), None)


def _statx_born(path):
    """Linux: the birth time of `path` from statx(2), which Python's `os.stat` leaves out; None: the file system or the
    C library has none."""
    buf = ctypes.create_string_buffer(256)                  # struct statx
    try:
        call = ctypes.CDLL(None, use_errno=True).statx
    except (OSError, AttributeError):
        return None
    call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_char_p]
    if call(-100, os.fsencode(path), 0, 0x800, buf) != 0:   # AT_FDCWD, STATX_BTIME
        return None
    mask, (sec, nsec) = struct.unpack_from("=I", buf, 0)[0], struct.unpack_from("=qI", buf, 80)     # stx_btime
    return sec + nsec / 1e9 if mask & 0x800 else None


def _born(path):
    """-> (when the folder `path` was made, how old it says it is), epoch seconds; (None, None): not known. OSError when it
    is not there. The two differ for a copy that kept its times: Linux tells when the copy was made, and its older mtime;
    macOS sets the birth time back to the mtime, so there both are the mtime."""
    st = os.stat(path)
    born = getattr(st, "st_birthtime", None)
    if born is None and sys.platform.startswith("linux"):
        born = _statx_born(path)
        if born is not None:
            return born, min(born, st.st_mtime)
    return born, born


def _since(rows, i, coarse):
    """When the repo that rows[i] renamed began at its old path: the latest of the earlier renames from or to that path (a
    folder above it counts too) and the folder's age; without a birth time, of the earlier deletes there too, and for a copy
    that kept its times of those before the copy was made. 0.0: not known."""
    olds, here, ts = rows[i][0], rows[i][1], rows[i][2]
    found, until = [0.0], ts
    for o2, n2, t2, _ in rows[:i]:
        if any(_tail(p, (*o2, n2)) is not None for p in olds):
            found.append(t2)
    for o2, n2, _, _ in rows[i + 1:]:                       # where the folder is now: a move keeps its birth time
        rest = _tail(here, o2)
        here = here if rest is None else n2 + rest
    try:
        born, age = _born(here)
        if born is not None and age <= ts - (COARSE if coarse else 0):           # else another folder, made there later
            found.append(age)
            if age == born:
                return max(found)                           # exact; a delete line is a local time, maybe logged late
            until = min(ts, born)                           # a copy: a delete before it was of the repo it took over from
    except (OSError, ValueError):
        pass
    return max(found + [t for g, t in _log_lines("delete.log", LOG_GONE)
                        if t < until and any(_tail(p, (g[0] or g[1],)) is not None for p in olds)])


def _merged(rec, more=()):
    """The record's rows, what only the status or the log has (module doc) and the rows `more`, each with its `since`."""
    status = _status_rows(read_json(str(config.home() / "term" / "rename_status.json")) or {})
    rows, coarse = (list(rec), ()) if rec else _from_log(status)
    # the rename of a status is there already under its own time, or (died after the record was written) a later one
    rows += [r for r in status if not any(x[2] == r[2] or ((x[0][0], x[1]) == (r[0][0], r[1]) and x[2] > r[2])
                                          for x in rows)]
    for r in more:
        if r[2] not in {x[2] for x in rows}:
            rows.append(r)
    rows.sort(key=lambda r: r[2])
    return [r if r[3] is not None else (*r[:3], _since(rows, i, r[2] in coarse)) for i, r in enumerate(rows)]


def renames():
    """Every successful rename, oldest first: [((old path, its other spellings ...), new path, unix time, since)]."""
    return _merged(read_json(str(record_path()), _rows) or [])


def current(path, created, rows=None):
    """Where the repo a run recorded as `path` at the unix time `created` is now; `path` itself when no rename applies
    (or its time is unknown). A path inside a renamed repo moves with it. `rows`: `renames()`, read once by the caller."""
    return place(path, created, renames() if rows is None else rows)[0]


def place(path, created, rows):
    """-> (`current`, since when it is there: the last rename's time, `created` when no rename applies)."""
    if not rows or not _abs(path) or created is None:
        return path, created
    here, moved, at = None, False, created
    for olds, new, ts, since in rows:
        if not moved and created >= ts:
            continue
        # a whole second (an older goal, a log line) may be any moment of it: the repo's own first second counts
        if (math.floor(since) if at == math.floor(at) else since) > at:
            continue
        if here is None:
            try:
                here = list(dict.fromkeys((os.path.normpath(path), os.path.realpath(path))))
            except (OSError, ValueError):                   # a lone surrogate no ccbridge writes
                return path, created
        tail = next((t for t in (_tail(p, olds) for p in here) if t is not None), None)
        if tail is not None:
            here, moved, at = [new + tail], True, ts        # it is at `new` since `ts`
    return (here[0], at) if moved else (path, created)


def touched(path, rows):
    """Whether some rename moved what was recorded as `path` at some time."""
    return bool(path) and any(_tail(os.path.normpath(path), r[0]) is not None for r in rows)


def stretches(path, first, last, rows):
    """[(start, end, place)], oldest first: where what was recorded as `path` from `first` to `last` is now. Cut where the
    place changes and whenever a repo left or came to `path`: the same one may have been elsewhere in between."""
    p = os.path.normpath(path)
    moves = {ts for olds, new, ts, _ in rows if _tail(p, (*olds, new)) is not None}
    cuts = sorted({first, last, *(t for _, _, ts, since in rows for t in (ts, since) if first < t < last)})
    out = []
    for t, end in zip(cuts, [*cuts[1:], last]):
        place = current(path, t, rows)
        if out and out[-1][2] == place and t not in moves:
            out[-1] = (out[-1][0], end, place)
        else:
            out.append((t, end, place))
    return out


def stretch_of(path, at, found, rows):
    """The index in `found` (`stretches` of `path`) of something recorded at the time `at`. A whole second may belong to
    the stretch that begins within it."""
    i = max(0, sum(s[0] <= at for s in found) - 1)
    place = current(path, at, rows)
    return next((k for k in (i, i + 1, i - 1) if 0 <= k < len(found) and found[k][2] == place), i)


# --- interactive conversations (`webusage`) ------------------------------------------------------
def with_old_paths(where, rows):
    """`where` {real repo path: project} plus the renames' old paths, project None: only moved conversations count."""
    out = dict(where)
    for olds, _, _, _ in rows:
        for o in olds:
            out.setdefault(os.path.realpath(o), None)
    return out


def _started(f):
    """(the unix time of the transcript's first timestamp, its mtime without one; its first `cwd` or None)."""
    from . import termctx
    key, at, cwd = str(f), None, None
    if key in _starts:
        return _starts[key]
    with open(f, "rb") as fh:
        head, mtime = fh.read(START_MAX), os.fstat(fh.fileno()).st_mtime
    for raw in head.split(b"\n"):
        try:
            row = json.loads(raw)
            at = at or termctx.parse_ts(row.get("timestamp"))
            cwd = cwd or (row.get("cwd") if _abs(row.get("cwd")) else None)
        except (ValueError, AttributeError, RecursionError):
            continue
        if at and cwd:
            break
    out = (at.timestamp() if at else mtime, cwd)
    if at and (cwd or len(head) == START_MAX):              # else the rest may still be written
        _starts[key] = out
    return out


def project_of(path, f, where, rows):
    """The project of the transcript `f` found under the repo path `path` of `where`; None: not one of the board's. A
    rename takes the files along (`termproject.follow`), so the path that counts is the one `f` began in, its `cwd`."""
    if not touched(path, rows):
        return where[path]
    at, cwd = _started(f)
    if cwd and touched(cwd, rows):
        now = current(cwd, at, rows)
        if now != cwd:
            return where.get(now) or os.path.basename(now)
        return where.get(os.path.realpath(cwd), where[path])
    now = current(path, at, rows)
    return where[path] if now == path else where.get(now) or os.path.basename(now)


def origins(path, rows):
    """`path` and every path from which some rename leads to it."""
    out = [path]
    for olds, new, _, _ in reversed(rows):
        for p in list(out):
            rest = _tail(p, (new,))
            out += [] if rest is None else [o + rest for o in olds if o + rest not in out]
    return out


# --- writing (`termrename` only; the caller holds the start lock and `termrepos._locked()`) -------
def spellings(real, known):
    """`known` plus every other path that leads to the folder `real` (by identity: APFS ignores case) and is, or is above,
    a path the board maps: of tasks, goals, REQs, ideas, logs, token audits, earlier renames. Call before the move. Never
    raises: an unreadable store must not stop a rename."""
    from . import eureka_store, ext, logs, tasks, termguard
    paths, want = set(), termguard.ident(real)
    eureka = (eureka_store.all_goals, eureka_store.all_reqs, eureka_store.all_ideas)        # they create the folder
    for read in (lambda: [t.data for t in tasks.all_tasks()], lambda: ext.call("tokaudit", "all_states", default=[]),
                 *(eureka if eureka_store.here() else ()),
                 lambda: _met(), lambda: [read_json(str(p)) for p in logs.root().glob("*/repo.json")],
                 lambda: [{"repo": r[1]} for r in renames()]):
        try:
            paths |= {os.path.normpath(d["repo"]) for d in read() if isinstance(d, dict) and _abs(d.get("repo"))}
        except Exception:  # noqa: BLE001 - see above
            continue
    for p in list(paths):
        while p != os.path.dirname(p) and os.path.dirname(p) not in paths:
            p = os.path.dirname(p)
            paths.add(p)
    return [real, *sorted({*known, *(p for p in paths if want and termguard.ident(p) == want)} - {real})]


def _met():
    """[{"repo": path}] of the store's table `repos`, [] with the store off."""
    from . import tasks
    if not tasks.on():
        return []
    from . import store_names
    return [{"repo": p} for p in store_names.repo_paths()]


def _left_behind():
    """[(its key in rename_status.json, the status)] of the renames that died after the move and before the store followed."""
    doc = read_json(str(config.home() / "term" / "rename_status.json")) or {}
    return [(k, r) for k, r in doc.items() if isinstance(r, dict) and r.get("state") == "renaming" and not r.get("followed")
            and _abs(r.get("old_path")) and _abs(r.get("path")) and _died_moved(r) and not os.path.lexists(r["old_path"])]


def follow(asked=None, locked=False):
    """Store on: the repository's row and tasks go along with a rename that was killed right after the move; else it would count as shared, its tasks as
    another repository's. Done once per rename: its status says so (`followed`). Not while something lies at the old path: whose the
    tasks are cannot be told then. `locked`: the caller holds the start lock and `termrepos._locked()`."""
    from . import resources, store_names, termrepos
    if not _left_behind():
        return
    with contextlib.ExitStack() as held:
        if not locked:
            held.enter_context(resources.lock())
            held.enter_context(termrepos._locked())
        for key, r in _left_behind():                       # again under the locks
            store_names.finish_rename(r["old_path"], r["path"], asked)
            termrepos.put_status(key, **dict(r, followed=True))


def _save(more=()):
    from . import ptyhost, termrepos
    path, rec, bad = termrepos.term_dir() / "renames.json", [], False
    try:
        with open(path, encoding="utf-8") as f:             # not `read_json`: an unreadable file must raise here
            doc = json.load(f)
        rec = _rows(doc)
        bad = not rec or len(rec) != len(doc["renames"])
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        bad = True
    rows = _merged(rec, more)
    if rows == rec and not bad:
        return
    if bad:                                                 # garbled: kept aside, never overwritten
        os.replace(path, f"{path}.bad-{int(time.time())}")
    if rows:
        ptyhost.write_json(str(path), {"renames": [
            {"old": olds[0], "new": new, "ts": ts, "aliases": list(olds[1:]), "since": since}
            for olds, new, ts, since in rows]})


def settle():
    """Copy what only the status or the log has into the record, before a rename overwrites that status. -> `renames()`,
    for `record`. A failed write never stops the rename."""
    rows = renames()
    try:
        _save()
    except Exception:  # noqa: BLE001 - `record` writes them
        pass
    return rows


def record(old, new, aliases=(), ts=None, known=()):
    """Add a successful rename made at `ts`, and those of `known` (`settle`) that could not be written before it. -> None,
    or why it could not be written (never raises: the folder has moved, the rename is done; after a Ctrl-C it is written
    again)."""
    row = ((old, *sorted({a for a in aliases if a != old})), new, time.time() if ts is None else ts, None)
    why = None
    for _ in range(2):
        try:
            _save([*known, row])
            return None
        except KeyboardInterrupt:
            why = "interrupted"
        except Exception as e:  # noqa: BLE001 - see above
            why = f"{type(e).__name__}: {e}"
            break
    return f"rename not recorded in renames.json ({why}): the run board reads it from the rename status"
