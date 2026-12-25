# -*- coding: utf-8 -*-
"""Whose a goal, REQ, idea or task is now, from the path and the time in its document (docs/ARCHITECTURE.md "Repositories and their
clones"). The documents keep the path they were made with; after a rename, or once the first clone is gone, that path is no folder or
another repository's, so two of them are never compared as they are written: `of(doc)` is what they are compared by."""
import os
import threading

from . import config, repoid, termalias, termguard

_lock = threading.Lock()
_cache = {"key": None, "rows": [], "live": []}


def _stat(p):
    try:
        st = os.stat(p)
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def merged(renames):
    """`termalias.renames()` and the changes of a first clone (`repoid.handed`), oldest first: both are read by `termalias.current`."""
    more = repoid.handed()
    return sorted([*renames, *more], key=lambda r: r[2]) if more else renames


def rows():
    """`merged` for the home of now, read again only when one of its files or the list of repositories changed, or the process
    of a rename that was under way has died (`termalias._died_moved`)."""
    term = config.home() / "term"                           # what `termalias.renames` reads
    key = (str(term), *(_stat(p) for p in (termalias.record_path(), term / "rename_status.json", term / "rename.log", term / "delete.log")),
           repoid.table())
    with _lock:
        hit = dict(_cache)
    if hit["key"] == key and all(termguard.owner_alive(r) for r in hit["live"]):
        return hit["rows"]
    live = termalias.under_way()                            # before the renames are read: a death in between is seen at the next call
    try:
        out = merged(termalias.renames())
    except Exception:  # noqa: BLE001 - a broken rename record: the paths as recorded, as `names_store.Repos` does
        out = merged([])
    with _lock:
        _cache.update(key=key, rows=out, live=live)
    return out


def of(doc):
    """The first clone, now, of the repository that `doc` (goal.json, req.json, idea.json) was made for; "" without a path."""
    from .webparts import parse_ts, ts_of
    path = doc.get("repo")
    if not isinstance(path, str) or not path:
        return ""
    moves = rows()
    if moves:
        path = termalias.current(path, ts_of(doc.get("created_ts")) or parse_ts(doc.get("created")), moves)
    return repoid.main(path)


def name(doc):
    """What the repository of `doc` is called now; "" without a path."""
    path = of(doc)
    return repoid.name(path) if path else ""


def had(path):
    """The other folders the repository of `path` has here, or had: a document may have been made with any of them."""
    t = repoid.table()
    r = t.rows.get(repoid.key(path)) or {}
    left = [c["path"] for c in r.get("left") or () if c.get("machine") in (None, t.here)]
    moves, out = rows(), {}
    for p in (path, *t.clones(r), *left, *(r.get("was") or ())):
        out.update(dict.fromkeys(termalias.origins(p, moves) if moves else [p]))
    out.pop(path, None)
    return list(out)
