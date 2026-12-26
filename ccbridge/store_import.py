# -*- coding: utf-8 -*-
"""`ccbridge store import [--from DIR] [--leave NAME] [--dry-run] [--abort]` (docs/design/STORE.md 4): the state in files becomes the store's, once.

The steps (`STEPS`): freeze, quiet, list, copy, load, prove, look again, switch. The marker (`store_freeze.Hold`) says how far it is, and the names of what
the import made. Until the COMMIT nothing but the marker, the dated copy and `machine-id` was made: a refusal takes them away again; a kill leaves them, and
the next `import` begins afresh, `--abort` clears up. After the COMMIT only the switch is left: the next `import` does it, `--abort` is refused. Whether
there was a COMMIT is asked of the server, under the lock the import's transaction holds, never guessed.

- One transaction per source; the proofs run inside it on the rows read back from it. What differs rolls all of it back.
- An original is only read. The rows come from the dated copy, whose files have the hash that was listed.
- `--dry-run`: the list, the rows in memory and the way back; no marker, nothing is written; the server is asked only about config `people`."""
import contextlib
import json
import os

from . import config, repoid_rows, resources, store, store_export, store_files, store_foreign, store_freeze, store_load, store_load_more, store_people, store_quiet
from .store_load import KEYS, TABLES, Stop

WHY = "ccbridge store import"
HOME = "home"                   # `imports.source` of this home's own files; else the folder of `--from`
STEPS = ("quiet", "list", "copy", "load", "prove", "look again", "commit", "saved", "switch", "done")      # `_at`: the tests kill it at each
LOCK = "ccbridge store import"  # an advisory lock from the first row to the COMMIT
CHUNK = 500                     # rows per INSERT
BY_PATH = ("tasks", "jobs", "goals", "reqs", "ideas", "texts", "notes", "kv", "counters")        # their keys come from names of files, not out of them
ONE = ("tasks",)                # its rows name each other: one statement


def _at(step):
    """The import has reached `step`."""


# --- the store's side --------------------------------------------------------------------------------------------------
def _writer():
    return store.Writer(store_load.ACTOR)


def _alone(tx):
    tx.run("SET LOCAL lock_timeout = '60s'")
    tx.run("SET LOCAL idle_in_transaction_session_timeout = 0")         # the proofs take their time between two questions
    tx.run("SELECT pg_advisory_xact_lock(hashtextextended(%(k)s, 0))", {"k": LOCK})


def imported(source):
    """{path: sha256} of what this source has in the store. An import whose process died is waited for: its COMMIT may still be on its way.
    A reader: the marker of a dead import does not stop it."""
    with store.reader() as tx:
        _alone(tx)
        rows = tx.all("SELECT DISTINCT ON (path) path, sha256 FROM imports WHERE source = %(s)s ORDER BY path, rev DESC", {"s": source})
    return {r["path"]: r["sha256"] for r in rows}


def _where(table, rows):
    """The rows of the store that have the keys of `rows`."""
    cols = KEYS[table]
    on = " AND ".join(f"t.{c} = k.{c}" for c in cols)
    return (f"FROM {table} t JOIN unnest({', '.join(f'%({c})s::text[]' for c in cols)}) AS k({', '.join(cols)}) ON {on}",
            {c: [r[c] for r in rows] for c in cols})


def _row(table, r):
    """How a text names a row: by its key where that is a file's or folder's name, else only by its table."""
    return f"{table} {' '.join(str(r[c]) for c in KEYS[table])}" if table in BY_PATH else f"a row of {table}"


def clashes(tx, l):
    """What the store has already under a key of the import: nothing is written over. A repository both know is one: its row stays."""
    out = []
    for t in TABLES:
        if not l.rows[t] or t in ("texts", "notes", "decisions", "findings"):       # they hang on an id that is looked at itself
            continue
        sql, args = _where(t, l.rows[t])
        had = tx.all(f"SELECT {', '.join('t.' + c for c in KEYS[t])} {sql}", args)
        if t == "repos":
            keys = {r["key"] for r in had}
            l.rows[t] = [r for r in l.rows[t] if r["key"] not in keys]
        else:
            out += [_row(t, r) for r in had]
    return out


def insert(tx, l):
    """All rows, table after table in the order the foreign keys need."""
    now = tx.one("SELECT pg_current_xact_id()::text AS x")["x"]
    for t in TABLES:
        rows = l.rows[t]
        if not rows:
            continue
        if t == "cursors":
            refs = [r["last_id"] for r in rows if r["last_id"]]
            ids = {r["ref"]: r["id"] for r in tx.all("SELECT ref, id FROM events WHERE ref = ANY(%(r)s)", {"r": refs})}
            for r in rows:
                if r["last_tx"] == store_load_more.IMPORT:
                    r["last_tx"], r["last_id"] = now, ids[r["last_id"]]
        cols = list(rows[0])
        if any(set(r) != set(cols) for r in rows):
            raise RuntimeError(f"rows of {t} with different columns")
        size = len(rows) if t in ONE else CHUNK
        for i in range(0, len(rows), size):
            with store_load.quietly(t):
                tx.run(f"INSERT INTO {t} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM json_populate_recordset(NULL::{t}, %(rows)s::json)",
                       {"rows": json.dumps(rows[i:i + size], default=lambda v: v.isoformat(), ensure_ascii=False)})


def read_back(tx, l):
    """The rows as the store has them, in the order of `l.rows`. Stop: a value is not what was written."""
    out = {}
    for t in TABLES:
        rows, out[t] = l.rows[t], []
        for i in range(0, len(rows), CHUNK):
            part = rows[i:i + CHUNK]
            sql, args = _where(t, part)
            got = {}
            for r in tx.all(f"SELECT {', '.join('t.' + c for c in part[0])} {sql}", args):
                k = tuple(r[c] for c in KEYS[t])
                if k in got:
                    raise Stop(f"nothing was imported: two rows of {t} have one key")
                got[k] = r
            for r in part:
                k = tuple(r[c] for c in KEYS[t])
                if got.get(k) != r:
                    bad = [c for c in r if (got.get(k) or {}).get(c) != r[c]]
                    raise Stop(f"nothing was imported: {_row(t, r)} came back from the store with another {', '.join(bad)}")
                out[t].append(got[k])
    return out


# --- the proofs --------------------------------------------------------------------------------------------------------
def prove(l, rows, files, read):
    """The way back from `rows` gives the files again, but for what the design's list allows, as often as the loaders counted it. -> that list"""
    old = store_export.Old(rows, {p: f.kind for p, f in files.items()}, l.source, bool(l.foreign), l.private)
    allowed, bad = store_export.compare(files, read, old)
    said = {k: n for k, n in allowed.items() if k != store_export.ADDED}
    if bad:
        raise Stop(f"nothing was imported: {len(bad)} file(s) would not come back from the store as they are: " + ", ".join(map(store_files.show, bad[:20])))
    if said != l.allowed or set(l.n) != set(files):
        raise Stop(f"nothing was imported: the counts differ: {said} left out by the way back, {l.allowed} by the way in")
    return allowed


# --- the report --------------------------------------------------------------------------------------------------------
def report(ls, l, allowed):
    """The table of counts, as lines: the same for a dry run and for the import."""
    kinds = {}
    for p, n in l.n.items():
        k = kinds.setdefault(ls.files[p].kind, [0, 0, 0])
        k[0], k[1], k[2] = k[0] + 1, k[1] + ls.files[p].bytes, k[2] + n
    out = [f"{'kind':<14}{'files':>8}{'rows':>9}{'MB':>9}"]
    out += [f"{k:<14}{f:>8}{n:>9}{b / 1e6:>9.1f}" for k, (f, b, n) in sorted(kinds.items())]
    out.append("rows per table: " + ", ".join(f"{t} {len(l.rows[t])}" for t in TABLES if l.rows[t]))
    for folder, table in (("tasks", "tasks"), ("jobs", "jobs"), ("eureka/goals", "goals"), ("eureka/reqs", "reqs"), ("eureka/ideas", "ideas")):
        if ls.folders[folder]:
            n = len(l.rows[table])
            out.append(f"{folder}/: {ls.folders[folder]} folders, {n} rows" + (f" ({ls.folders[folder] - n} without a document)" if ls.folders[folder] != n else ""))
    by = {"file": 0, "dropped": 0, "other": 0, "tree": 0}
    for f in ls.of("file", "dropped").values():
        by[f.kind if f.kind in by else f.fate] += 1
    out.append(f"stay files: {by['file']}, {by['other']} of any other name, and {by['tree']} folders that are not looked into; replaced by a row: {by['dropped']}")
    if ls.left:
        out.append("left out by --leave, not looked into: " + ", ".join(map(store_files.show, ls.left)))
    bad = sum(r["book"] == "unreadable" for r in l.rows["notes"])
    if bad:
        out.append(f"lines nobody can read, kept as they are: {bad}")
    out += [f"left out: {k}: {n}" for k, n in sorted(allowed.items())]
    return out


# --- load --------------------------------------------------------------------------------------------------------------
def _load(source, ls, read):
    known, foreign = (), source != HOME
    if not foreign:
        known = store_files.panes(ls.root)
    files = ls.of("table")
    l = store_load.Load(source, files, read, known, store_foreign.ORIGIN if foreign else None)
    for p, f in ls.files.items():
        if f.kind == "findings":                                # the file stays; its rows are for lists
            with contextlib.suppress(OSError, ValueError, RecursionError, TypeError, AttributeError), open(os.path.join(ls.root, p), "rb") as fh:
                d = store_load.parse(fh.read().decode("utf-8"))
                items = d.get("findings") if isinstance(d, dict) else d
                if isinstance(items, list):
                    _t, impl, _r, review, _f = p.split("/")
                    store_load_more.findings(l, impl, review, items)
    return l, files


def _source(folder):
    """(`imports.source`, the folder)"""
    home = os.path.realpath(config.home())
    if folder is None or os.path.realpath(folder) == home:
        return HOME, home
    root = os.path.realpath(os.path.expanduser(folder))
    if not os.path.isdir(root):
        raise Stop(f"{root} is no folder: nothing was changed")
    return root, root


def dry_run(folder=None, say=print, leave=()):
    source, root = _source(folder)
    ls = store_files.listing(root, store_files.leave(root, leave))
    store_files.check(ls)
    read = store_files.reader(root, ls.files, {})
    l, files = _load(source, ls, read)
    if source != HOME and store.enabled():
        with store.reader() as r:
            names = store_foreign.adapt(l, store_foreign.taken(r))
        store_foreign.say_names(names, say)
    allowed = prove(l, l.rows, files, read)
    for line in report(ls, l, allowed) + (store_people.authors_seen() if source == HOME else []):
        say(line)
    say("dry run: nothing was changed")
    return 0


# --- the import --------------------------------------------------------------------------------------------------------
def _undo(m):
    """What an import that saved nothing had made."""
    store_files.remove_copy(str(config.home()), m.get("copy"))
    if m.get("made_machine_id"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(config.home() / repoid_rows.MACHINE)


def _note(h, **more):
    """Into the marker, before the thing is made."""
    h.marker = dict(h.marker, **more)
    h.stage(h.marker.get("stage"))


def _step(h, name):
    h.stage(name)
    _at(name)


def _changed(ls, had):
    files = ls.of("table")
    return sorted(p for p in set(files) | set(had) if p not in files or files[p].sha != had.get(p))


def run(folder=None, dry=False, before=None, say=print, leave=()):
    """`before()`: a restore point, asked for before the first row. `leave`: folders at the top that hold no state; the marker keeps them. -> the exit code; StoreError: nothing was changed, or what to do is in it."""
    if dry:
        return dry_run(folder, say, leave)
    config.refuse_forbidden_home("import into the store", store.StoreError)
    dead = (store_freeze.marker() or {}).get("source")
    if dead not in (None, HOME) and (folder is None or os.path.realpath(os.path.expanduser(folder)) == dead) and imported(dead):
        if not os.path.isdir(dead):
            return _end_saved(dead, say)
        folder = dead                                           # its rows are saved: a plain `store import` ends it too
    source, root = _source(folder)
    leave = store_files.leave(root, leave)
    had, old = imported(source), store_freeze.marker()          # also: is the server there, with the right version
    if source != HOME and not imported(HOME):
        raise Stop("this home comes first: ccbridge store import, then --from; nothing was changed")
    if old is None and store.enabled():
        if not had and source == HOME:
            raise Stop("the store is on, so the files are not the truth any more: nothing was imported")
        if had:
            return _again(root, had, say, leave)
    if old is not None and old.get("source", source) != source:
        raise Stop(f"an import of {old['source']} is not finished: end that one first, or `ccbridge store import --abort`; nothing was changed")
    with store_freeze.hold(WHY, resources.lock) as h:
        resumed = h.marker.get("source") is not None
        try:
            leave = sorted({*leave, *store_files.left_before(root, h.marker.get("leave") or ())})
            _note(h, source=source, leave=leave)
            had = imported(source)
            ls = None
            if had:
                changed = _changed(store_files.listing(root, leave), had)
                if changed and not resumed:
                    raise Stop(f"{len(changed)} file(s) changed since the import, the store was off meanwhile: taking those in comes with `ccbridge store off`; "
                               "nothing was changed: " + ", ".join(map(store_files.show, changed[:20])))
            else:
                _undo(h.marker)
                h.marker = {k: v for k, v in h.marker.items() if k not in ("copy", "made_machine_id")}
                ls = _take_in(h, source, root, before, say, leave)
        except BaseException as e:
            _refused(h, source, e, bool(had))
            raise
        _step(h, "switch")
        _switch(root, source)
        _at("done")
        h.lift()
    if ls is None:
        say("the rows were saved already" + (f"; {len(changed)} file(s) changed since and were NOT taken in: " + ", ".join(map(store_files.show, changed[:20]))
                                            if changed else ""))
    say("done: the store is on; the old files stay where they are, nothing reads them any more")
    return 0


def _end_saved(source, say):
    """What is left of an import whose rows are saved and whose folder is gone: the switch."""
    with store_freeze.hold(WHY, resources.lock) as h:
        if h.marker.get("source") is None:                      # somebody ended it a moment ago
            h.lift()
        if h.marker.get("source") != source:
            raise Stop("that import was ended meanwhile: nothing was changed")
        _step(h, "switch")
        _switch(source, source)
        _at("done")
        h.lift()
    say(f"the rows were saved already; {store_files.show(source)} is not there any more, so nobody looked whether its files changed since")
    say("done: the store is on")
    return 0


def _again(root, had, say, leave):
    changed = _changed(store_files.listing(root, leave), had)
    if changed:
        raise Stop(f"imported already, the store is the truth. {len(changed)} file(s) changed since and were not taken in: " +
                   ", ".join(map(store_files.show, changed[:20])))
    say(f"imported already: all {len(had)} files are as they were taken in, nothing was changed")
    return 0


def _refused(h, source, e, had):
    """An error before the switch: everything goes back, unless the rows are saved or nobody can say so. Then the marker stays."""
    if not had:
        if isinstance(e, store.Down) and getattr(e, "begun", False):
            return
        try:
            if imported(source):
                return
        except store.StoreError:
            if h.marker.get("stage") not in ("quiet", "list", "copy", None):
                return
        _undo(h.marker)
    elif h.marker.get("stage") is not None:
        return
    h.lift()


def _take_in(h, source, root, before, say, leave):
    _step(h, "quiet")
    busy = store_quiet.running()
    if busy:
        raise Stop(f"{'; '.join(busy[:5])}{f'; and {len(busy) - 5} more' if len(busy) > 5 else ''}: nothing was changed. Wait for the end, or "
                   "`ccbridge stopall` first")
    if not (config.home() / repoid_rows.MACHINE).exists():
        _note(h, made_machine_id=True)
        repoid_rows.keep_machine()
    _step(h, "list")
    ls = store_files.listing(root, leave)
    store_files.check(ls)
    name = store_files.copy_name(str(config.home()))
    _note(h, copy=name)
    _step(h, "copy")
    copy = os.path.join(os.path.realpath(config.home()), name)
    store_files.copy(ls, copy)
    if before:
        before()
    _step(h, "load")
    read = store_files.reader(copy, ls.files)
    l, files = _load(source, ls, read)
    with _writer().transaction() as tx:
        _alone(tx)
        if source != HOME:
            store_foreign.say_names(store_foreign.adapt(l, store_foreign.taken(tx)), say)
        clash = clashes(tx, l)
        if clash:
            raise Stop(f"nothing was imported, the store has {len(clash)} of these already: " + ", ".join(list(dict.fromkeys(clash))[:20]))
        insert(tx, l)
        _take_note(tx, source, files, l)
        _step(h, "prove")
        allowed = prove(l, read_back(tx, l), files, read)
        n = tx.one("SELECT count(*) AS n FROM imports WHERE source = %(s)s", {"s": source})["n"]
        if n != len(files):
            raise Stop(f"nothing was imported: {len(files)} files, but {n} notes of them")
        lines = report(ls, l, allowed)
        tx.event("system", "ccbridge", ("store import: " + lines[-1 if len(lines) < 2 else [x.startswith("rows per") for x in lines].index(True)])[:500],
                 ref=f"import:{source}")
        if source == HOME:
            with store_load.quietly("people"):
                lines += store_people.take_authors(tx, config.load()["people"])
        _step(h, "look again")
        changed = store_files.differ(ls, store_files.listing(root, leave))
        if changed:
            raise Stop("nothing was imported, these changed meanwhile (a pane with old code that does not know the freeze?): " +
                       ", ".join(map(store_files.show, changed[:20])))
        _step(h, "commit")
    _step(h, "saved")
    for line in lines:
        say(line)
    say(f"copy of the old files: {copy}")
    return ls


def _take_note(tx, source, files, l):
    rows = [{"source": source, "path": p, "rev": 1, "sha256": f.sha, "bytes": f.bytes, "rows": l.n[p], "target": f.kind} for p, f in files.items()]
    for i in range(0, len(rows), CHUNK):
        tx.run("INSERT INTO imports (source, path, rev, sha256, bytes, rows, target, at) SELECT source, path, rev, sha256, bytes, rows, target, now() "
               "FROM json_populate_recordset(NULL::imports, %(rows)s::json)", {"rows": json.dumps(rows[i:i + CHUNK])})


def _switch(root, source):
    """After the COMMIT; may run again. The brake's private halves (argv, environments) go into their 0600 files, never over one that is there."""
    if source == HOME:
        from . import store_brake
        for p in ("pause.json", "stopall.json"):
            s = store_load_more.spec(p)
            to = store_brake._path(s, "private", store_load.WHO)
            if os.path.exists(os.path.join(root, p)) and not to.exists():
                with open(os.path.join(root, p), encoding="utf-8") as fh:
                    store_brake._save(to, {"doc": s[1](json.load(fh))})
        if not store.enabled():
            config.save({"store": "on"}, defaults=False)


def abort(say=print):
    """Take the marker of an import that died away, and what it had made; refused once its rows are saved."""
    m = store_freeze.marker()
    if m is None:
        say("no import is under way: nothing to do")
        return 0
    with store_freeze.hold(m.get("why") or WHY, resources.lock) as h:
        source, stage = h.marker.get("source") or HOME, h.marker.get("stage")
        if stage not in (None, "quiet", "list", "copy"):        # before "load" no row was written: no need for the server
            if imported(source):
                raise store.StoreError("the rows are saved already: `ccbridge store import` again finishes it; nothing was changed")
        _undo(h.marker)
        h.lift()
    say("the import was taken back: the marker is gone, the files are the truth as before")
    return 0


# --- the way back ------------------------------------------------------------------------------------------------------
def export(dest, say=print):
    """`ccbridge store export DIR`: the old layout of the whole store, into an empty folder."""
    with store.reader() as r:
        order = {"notes": "id", "events": "id", "decisions": "rev", "messages": "at, id"}
        rows = {t: r.all(f"SELECT {'*' if t != 'jobs' else 'id, task_id, state, doc, result'} FROM {t} ORDER BY {order.get(t, ', '.join(KEYS[t]))}")
                for t in TABLES}
        paths = {x["path"]: x["target"] for x in r.all("SELECT path, target FROM imports WHERE source = %(s)s", {"s": HOME})}
        authors = store_people.old_authors(r, config.load()["people"])
    from . import store_brake
    private = {}
    for p in ("pause.json", "stopall.json"):
        f = store_brake._path(store_load_more.spec(p), "private", store_load.WHO)
        private[f.name] = store_brake._load(f)
    old = store_export.Old(rows, paths, private=private)
    if authors:
        old.files["config.json"] = {"people": authors}          # the one key of it that the store has taken over
    n = store_export.write(old, os.path.abspath(os.path.expanduser(dest)))
    say(f"{n} files written to {dest}")
    if old.left:
        say(f"not in them: {old.left} events the store wrote itself; the old layout has no line for those yet")
    return 0
