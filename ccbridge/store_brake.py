# -*- coding: utf-8 -*-
"""The documents of the emergency brake in the store (docs/design/STORE.md 5, step 7b second half): `<person>/pause` and `<person>/stopall`.
Only for config `store` "on"; the callers are `pause` and `stopall`, each under its own lock file, which stays the one writer's.

    d = view(SPEC)                       # never raises for a server that is away: then d["down"] says so and the caller holds every start
    d = view(SPEC, strict="pause off")   # raises instead, and says what needed the server
    d = update(SPEC, fn)                 # fn(d) changes it; the server is needed
    d = update(SPEC, fn, late=True)      # what was done already (a stop, a start): without the server it waits in a file

SPEC = (name, shape, item): `shape(d)` makes any document well-formed; `item(e)` is the item of an entry of its lists.

- **What may hold a secret is never in the row**: every role of the database reads `kv`. Of background work the row has only `OPEN`
  (pid, start, label ...); argv, cwd, environment, output files, its shown name and the error texts are in the 0600 file the row names (`private`).
- **`<name>-private-<person>.json`** {"doc": the whole document as last saved, "old": the one before, while a change is being saved}. It is written before the
  row, so no row names what is not there. It is also what this home knows while the server is away: "old" while there is one, the change was not confirmed.
- **`<name>-wait-<person>.json`** {"id", "base", "doc"}: the document as a brake left it without the server, and the saved one it began from. The
  next `update` that reaches the server takes it in, in its own transaction; the row keeps the `id` (`taken`), so a crash before the
  file is gone takes nothing in twice. Did the row change meanwhile, both lists are kept (`_join`). A person nobody knows yet: "" in the name.
- **One of the two cannot be read** (cut off, not JSON): readers hold every start and `pause off` / Restart all refuse; a brake (`late`) moves it aside
  (`<file>.corrupt`), says so ("moved" of its answer, the log) and stops all the same."""
import contextlib
import copy
import json
import os
import re
import secrets

from . import config, corehome, orch_base, orch_ident, store, store_kv

OPEN = ("kind", "pid", "start", "pgid", "tree", "label", "req", "run", "name", "task", "stopping", "by")
OPEN_ENTRY = ("item", "n", "next_ts", "starting", "told")
ASIDE = ("private", "taken", "down", "moved")   # of the row or of an answer, no part of the document
LOCKED = ("stopping", "stopped")


# --- the two files ------------------------------------------------------------------------------------------------------
def _path(spec, part, pid):
    return config.home() / f"{spec[0]}-{part}{'-' + pid if pid else ''}.json"


class Unreadable(store.StoreError):
    """One of the two files, `path`, is there and cannot be read."""
    def __init__(self, text, path=None):
        super().__init__(text)
        self.path = path

    @classmethod
    def of(cls, path, why):
        return cls(f"cannot read {path} ({why}): it may name stopped work; look at it, then move it away", path)


def _load(p):
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise Unreadable.of(p, type(e).__name__) from e
    if not isinstance(d, dict) or not isinstance(d.get("doc"), dict):
        raise Unreadable.of(p, "no document")
    return d


def _aside(p):
    """Move the unreadable `p` away, never over an earlier one. -> what to say."""
    n, to = 1, p.with_name(p.name + ".corrupt")
    while os.path.lexists(to):
        n, to = n + 1, p.with_name(f"{p.name}.corrupt-{n + 1}")
    with contextlib.suppress(FileNotFoundError):
        os.replace(p, to)
    return f"{p.name} could not be read and is {to.name} now: work stopped before may be missing from the list, or cannot be started again by itself"


def _save(p, d):
    from .stopall_bg import write_private
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    write_private(p, d)


def _here(spec):
    """Whose the files are when the server cannot say it: the one person who has some in this home, else ""."""
    with contextlib.suppress(store.StoreError):
        return orch_ident.person()
    name = re.compile(re.escape(spec[0]) + r"-(?:private|wait)-(.+)\.json")
    with contextlib.suppress(OSError):
        found = {m[1] for m in map(name.fullmatch, os.listdir(config.home())) if m}
        return found.pop() if len(found) == 1 else ""
    return ""


def waiting(spec):
    """Does something wait to be taken in? Asks no server."""
    with contextlib.suppress(OSError):
        return any(n.startswith(f"{spec[0]}-wait") and n.endswith(".json") for n in os.listdir(config.home()))
    return False


# --- a document and its two halves --------------------------------------------------------------------------------------
def _dict(row):
    return row if isinstance(row, dict) else {}


def _key(spec, e):
    from . import stopall
    return stopall._key(spec[2](e))


def _open(spec, e):
    """An entry of "bg" without what only the private file has."""
    x = spec[2](e) if isinstance(e, dict) else None
    if not isinstance(x, dict):
        return e
    pub = {k: v for k, v in x.items() if k in OPEN or k == "private"}
    if pub != x:
        pub["private"] = True
    return pub if x is e else dict({k: v for k, v in e.items() if k in OPEN_ENTRY}, item=pub, **({"private": True} if set(e) - set(OPEN_ENTRY) else {}))


def _public(spec, d):
    """The row's half of `d`."""
    d = {k: copy.deepcopy(v) for k, v in d.items() if k not in ASIDE}
    d["stopped"]["bg"] = [_open(spec, e) for e in d["stopped"].get("bg") or []]
    d.pop("errors", None)                       # they name commands
    for k, inner in (("safe", "busy"), ("last_restart", "errors")):
        if isinstance(d.get(k), dict):
            d[k].pop(inner, None)
    return d


def _whole(spec, row, files):
    """The row with what the private file adds. -> (document, was every private part there)."""
    d, ok = spec[1]({k: copy.deepcopy(v) for k, v in row.items() if k not in ASIDE}), True
    known = {}
    for f in files:                             # the later one wins
        for e in (((f or {}).get("stopped") or {}).get("bg") or []):
            if isinstance(e, dict):
                known[_key(spec, e)] = e
        for k, inner in ((None, "errors"), ("safe", "busy"), ("last_restart", "errors")):
            src, to = ((f or {}), d) if k is None else ((f or {}).get(k), d.get(k))
            if isinstance(src, dict) and isinstance(to, dict) and inner in src:
                to[inner] = copy.deepcopy(src[inner])
    out = []
    for e in d["stopped"]["bg"]:
        x, had = spec[2](e) if isinstance(e, dict) else None, None
        if isinstance(x, dict) and (x.get("private") or e.get("private")):
            had = known.get(_key(spec, e))
            ok = ok and had is not None
        if had is not None:
            more = {k: v for k, v in copy.deepcopy(spec[2](had)).items() if k not in OPEN}
            item = dict({k: v for k, v in x.items() if k != "private"}, **more)
            e = item if x is e else dict({k: v for k, v in e.items() if k != "private"}, item=item, **{
                k: copy.deepcopy(v) for k, v in had.items() if k not in OPEN_ENTRY})
        out.append(e)
    d["stopped"]["bg"] = out
    return d, ok


def _tag(spec, d, kind, e):
    """Which pause / Stop all listed the entry: a later one lists it anew."""
    if isinstance(e, dict) and "n" in e:
        return e["n"]
    marks = d.get("marks") if isinstance(d.get("marks"), dict) else {}
    return (marks.get(kind) or {}).get(_key(spec, e))


def _join(spec, row, base, doc):
    """What a brake left (`doc`, begun from `base`) and a row that is not `base`: nothing stopped is lost, a brake stays on."""
    if base is not None and _public(spec, base) == _public(spec, row):
        return doc
    base, out = spec[1](copy.deepcopy(base or {})), copy.deepcopy(row)
    on = doc.get("paused") is True or doc.get("state") in LOCKED
    if on:
        out.update({k: copy.deepcopy(v) for k, v in doc.items() if k not in ("stopped", "marks", "seq")})
        if "safe" not in doc:                   # it cut the wait of a safe stop, or that is over
            out.pop("safe", None)
    out["owed"] = bool(out.get("owed") or doc.get("owed"))
    if not out["owed"]:
        del out["owed"]
    out["seq"] = n = max(d.get("seq") if isinstance(d.get("seq"), int) else 0 for d in (row, doc)) + 1
    if doc.get("paused") is True:
        out["on_seq"] = n
    for kind, entries in doc["stopped"].items():
        was, now = ({_key(spec, e): e for e in d["stopped"].get(kind) or []} for d in (base, out))
        new = {_key(spec, e): e for e in entries}
        for k, e in was.items():                # gone from the brake's list: started, or ended by itself
            if k not in new and k in now and _tag(spec, out, kind, now[k]) == _tag(spec, base, kind, e):
                del now[k]
        for k, e in new.items():
            if k in was and _tag(spec, doc, kind, e) == _tag(spec, base, kind, was[k]) and (
                    e == was[k] or k not in now or _tag(spec, out, kind, now[k]) != _tag(spec, base, kind, was[k])):
                continue                        # not the brake's; or somebody took or listed it since
            now[k] = dict(copy.deepcopy(e), n=n) if isinstance(e, dict) and "n" in e else copy.deepcopy(e)
            if "marks" in doc:
                out.setdefault("marks", {}).setdefault(kind, {})[k] = n
        out["stopped"][kind] = list(now.values())
    return out


# --- reading and changing -----------------------------------------------------------------------------------------------
def _waits(spec, pid):
    """[(path, what waits)] for this person: also what was left before anybody knew whose home this is."""
    got = [(p, _load(p)) for p in dict.fromkeys((_path(spec, "wait", ""), _path(spec, "wait", pid)))]
    return [(p, w) for p, w in got if w]


def _joined(spec, d, row, waits):
    for _p, w in waits:
        if w.get("id") not in (row.get("taken") or []):
            base = w.get("base")
            d = _join(spec, d, spec[1](base) if isinstance(base, dict) else None, spec[1](w["doc"]))
    return d


def _from_files(spec):
    """What this home knows without the server: what waits, else the document as last saved."""
    pid = _here(spec)
    waits = _waits(spec, pid)
    f = _load(_path(spec, "private", pid)) or {}
    kept = f["old"] if isinstance(f.get("old"), dict) else f.get("doc")         # "old" is there: nobody knows whether "doc" was saved
    if waits:                                   # the person's own, else the one of nobody known
        return pid, kept, spec[1](copy.deepcopy(waits[-1][1]["doc"])), waits[-1]
    return pid, kept, spec[1](copy.deepcopy(kept or {})), None


def view(spec, strict=""):
    """The document, well-formed; an object of the caller's own. The core in an account of its own is nobody: it has none, and an empty one says so."""
    if corehome.is_core() and not orch_ident.acts_for():
        return spec[1]({})
    try:
        pid = orch_ident.person()
        for _ in range(3):                      # a change between the two looks: its private file is there by now
            files = _load(_path(spec, "private", pid)) or {}
            row = _dict(store_kv.read(f"{pid}/{spec[0]}"))
            d, ok = _whole(spec, row, (files.get("old"), files.get("doc")))
            if ok:
                break
        return _joined(spec, d, row, _waits(spec, pid))
    except store.StoreError as e:
        if strict:
            raise type(e)(f"{strict} needs the store, nothing was started: {e}") from e
        why = str(e)
    try:
        d = _from_files(spec)[2]
    except store.StoreError as e:
        d, why = spec[1]({}), str(e)
    d["down"] = why
    return d


def update(spec, fn, late=False):
    """`fn(d)` under the row's lock; the caller holds the document's lock file. -> `d` as it is then ("moved": files set aside, `late` only)."""
    if not late:
        return _update(spec, fn)
    moved = []
    while True:                                 # ends: each file is moved once, and there are three
        try:
            d = _late(spec, fn)
            break
        except Unreadable as e:                 # the brake stops all the same
            moved.append(_aside(e.path))
    if not moved:
        return d
    from . import stopall
    stopall._log(config.load(), "; ".join(moved), "warn")
    return dict(d, moved=moved)


def _late(spec, fn):
    try:
        return _update(spec, fn)
    except Unreadable:
        raise
    except store.StoreError as e:
        why = str(e)
    pid, kept, d, wait = _from_files(spec)
    was = copy.deepcopy(d)
    fn(d)
    d.pop("down", None)
    if d != was:
        p = wait[0] if wait else _path(spec, "wait", pid)
        _save(p, {"id": secrets.token_hex(8), "base": wait[1].get("base") if wait else kept, "doc": d})
    return dict(d, down=why)


def refusal(msg, stopped):
    """The error of a start that is held: a refusal (exit 2), but a store that is away is a failure (exit 1), as for every command."""
    from . import pause, stopall, tasks
    away = tasks.on() and not stopped and (pause.read().get("down") or stopall.read().get("down")) and not pause.read()["paused"]
    return store.Down(msg) if away else orch_base.OrchestratorError(msg)


def _update(spec, fn):
    pid = orch_ident.person()
    path, waits = _path(spec, "private", pid), _waits(spec, pid)
    files, out = _load(path) or {}, {}

    def change(row):
        row = _dict(row)
        old, _ok = _whole(spec, row, (files.get("old"), files.get("doc")))
        d = _joined(spec, copy.deepcopy(old), row, waits)
        fn(d)
        d.pop("down", None)
        out["doc"] = d
        if d == old and not waits:
            return row or None
        _save(path, {"doc": d, "old": old})
        return dict(_public(spec, d), private=path.name, taken=[w.get("id") for _p, w in waits] or row.get("taken") or [])
    try:
        store_kv.change(f"{pid}/{spec[0]}", change)
    except store.StoreError as e:
        if "doc" in out and files and not getattr(e, "unsure", False):
            _save(path, files)                  # not saved: what this home knows is still the old one
        raise
    if waits or files.get("doc") != out["doc"] or "old" in files:
        _save(path, {"doc": out["doc"]})
    for p, _w in waits:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(p)
    return out["doc"]
