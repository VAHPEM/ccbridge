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
from .store_load import TABLES, Stop
from .store_rows import HOME, alone, clashes, insert, note, read_back

WHY = "ccbridge store import"
STEPS = ("quiet", "list", "copy", "load", "prove", "look again", "commit", "saved", "switch", "done")      # `_at`: the tests kill it at each


def _at(step):
    """The import has reached `step`."""


# --- the store's side --------------------------------------------------------------------------------------------------
def _writer():
    return store.Writer(store_load.ACTOR)


def imported(source):
    """{path: sha256} of what this source has in the store. An import whose process died is waited for: its COMMIT may still be on its way.
    A reader: the marker of a dead import does not stop it."""
    with store.reader() as tx:
        alone(tx)
        rows = tx.all("SELECT DISTINCT ON (path) path, sha256 FROM imports WHERE source = %(s)s ORDER BY path, rev DESC", {"s": source})
    return {r["path"]: r["sha256"] for r in rows if r["sha256"]}        # without one: a file that is gone (`store_back.GONE`)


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
            store_load_more.load_findings(l, ls.root, p)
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


def dry_run(folder=None, say=print, leave=(), take=(), keep=()):
    source, root = _source(folder)
    if source == HOME and not store.enabled() and (config.home() / "store" / "server.json").exists():
        try:
            back = _open(source)
        except store.Down:
            back = False
            say("no server answers: whether the store has some of this from before is not known; the files are counted as for a first import")
        if back:
            from . import store_again
            return store_again.dry_run(root, say, store_files.leave(root, leave), take, keep)
    _nothing_to_choose(take, keep)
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


def step(h, name):
    h.stage(name)
    _at(name)


def _nothing_to_choose(take, keep):
    if take or keep:
        raise Stop("--take and --keep are for files that changed after `ccbridge store off`; nothing was changed")


def _changed(ls, had):
    files = ls.of("table")
    return sorted(p for p in set(files) | set(had) if p not in files or files[p].sha != had.get(p))


def run(folder=None, dry=False, before=None, say=print, leave=(), take=(), keep=()):
    """`before()`: a restore point, asked for before the first row. `leave`: folders at the top that hold no state; the marker keeps them. `take`, `keep`:
    `store_again`. -> the exit code; StoreError: nothing was changed, or what to do is in it."""
    if dry:
        return dry_run(folder, say, leave, take, keep)
    config.refuse_forbidden_home("import into the store", store.StoreError)
    _no_way_back(store_freeze.marker())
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
        _nothing_to_choose(take, keep)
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
            changed = None
            if had and not _open(source):
                _nothing_to_choose(take, keep)
                changed = _changed(store_files.listing(root, leave), had)
                if changed and not resumed:
                    raise Stop(f"{len(changed)} file(s) changed since the import, but the store was not switched off by `{store_freeze.OFF}`, so they may be older than "
                               "what it has; nothing was changed: " + ", ".join(map(store_files.show, changed[:20])))
            else:
                _undo(h.marker)
                h.marker = {k: v for k, v in h.marker.items() if k not in ("copy", "made_machine_id")}
                if had:
                    from . import store_again
                    store_again.take_in(h, root, say, leave, take, keep)
                else:
                    _nothing_to_choose(take, keep)
                    _take_in(h, source, root, before, say, leave)
        except BaseException as e:
            _refused(h, source, e)
            raise
        step(h, "switch")
        _switch(root, source)
        _at("done")
        h.lift()
    if changed is not None:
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
        step(h, "switch")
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


def _open(source):
    """Was the store switched off by `store off`, and nothing of the files taken in since?"""
    from . import store_again
    if source != HOME:
        return False
    with store.reader() as r:
        return store_again.away(r)


def _refused(h, source, e):
    """An error before the switch: everything goes back, unless the rows are saved or nobody can say so. Then the marker stays."""
    if isinstance(e, store.Down) and getattr(e, "begun", False) and h.marker.get("stage") is not None:
        return
    try:
        if imported(source) and not _open(source):
            if h.marker.get("stage") is None:
                h.lift()
            return
    except store.StoreError:
        if h.marker.get("stage") not in ("quiet", "list", "copy", None):
            return
    _undo(h.marker)
    h.lift()


def copied(h, root, leave):
    """The steps "quiet", "list" and "copy". -> (the listing, the folder of the copy)"""
    step(h, "quiet")
    busy = store_quiet.running()
    if busy:
        raise Stop(f"{'; '.join(busy[:5])}{f'; and {len(busy) - 5} more' if len(busy) > 5 else ''}: nothing was changed. Wait for the end, or "
                   "`ccbridge stopall` first")
    if not (config.home() / repoid_rows.MACHINE).exists():
        _note(h, made_machine_id=True)
        repoid_rows.keep_machine()
    step(h, "list")
    ls = store_files.listing(root, leave)
    store_files.check(ls)
    name = store_files.copy_name(str(config.home()))
    _note(h, copy=name)
    step(h, "copy")
    copy = os.path.join(os.path.realpath(config.home()), name)
    store_files.copy(ls, copy)
    return ls, copy


def look_again(ls, root, leave):
    changed = store_files.differ(ls, store_files.listing(root, leave))
    if changed:
        raise Stop("nothing was imported, these changed meanwhile (a pane with old code that does not know the freeze?): " +
                   ", ".join(map(store_files.show, changed[:20])))


def _take_in(h, source, root, before, say, leave):
    ls, copy = copied(h, root, leave)
    if before:
        before()
    step(h, "load")
    read = store_files.reader(copy, ls.files)
    l, files = _load(source, ls, read)
    with _writer().transaction() as tx:
        alone(tx)
        if source != HOME:
            store_foreign.say_names(store_foreign.adapt(l, store_foreign.taken(tx)), say)
        clash = clashes(tx, l)
        if clash:
            raise Stop(f"nothing was imported, the store has {len(clash)} of these already: " + ", ".join(list(dict.fromkeys(clash))[:20]))
        insert(tx, l)
        _take_note(tx, source, files, l)
        step(h, "prove")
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
        step(h, "look again")
        look_again(ls, root, leave)
        step(h, "commit")
    step(h, "saved")
    for line in lines:
        say(line)
    say(f"copy of the old files: {copy}")
    return ls


def _take_note(tx, source, files, l):
    note(tx, [{"path": p, "rev": 1, "sha256": f.sha, "bytes": f.bytes, "rows": l.n[p], "target": f.kind} for p, f in files.items()], source)


def halves(root, kept=()):
    """The brake's private halves, from the files in `root`. Of one in `kept` the row stayed as it was, so its half is the one `store off` put aside."""
    from . import store_back, store_brake
    for p in ("pause.json", "stopall.json"):
        s = store_load_more.spec(p)
        to, name = store_brake._path(s, "private", store_load.WHO), store_back.last()[1]
        if to.exists():
            continue
        old = store_brake._load(to.parent / name / to.name) if p in kept and name else None
        if old is None and os.path.exists(os.path.join(root, p)):
            with open(os.path.join(root, p), encoding="utf-8") as fh:
                old = {"doc": s[1](json.load(fh))}
        if old is not None:
            store_brake._save(to, old)


def _switch(root, source):
    """After the COMMIT; may run again. The brake's private halves (argv, environments) go into their 0600 files, never over one that is there."""
    if source == HOME:
        from . import store_back
        with store.reader() as r:
            kept = {p for p, x in store_back.imports(r).items() if x["target"] == store_back.KEPT}
        halves(root, kept)
        if not store.enabled():
            config.save({"store": "on"}, defaults=False)


def _no_way_back(m):
    if (m or {}).get("why") == store_freeze.OFF:
        raise Stop(f"`{store_freeze.OFF}` is not finished: end that one first, with the same command; nothing was changed")


def abort(say=print):
    """Take the marker of an import that died away, and what it had made; refused once its rows are saved."""
    m = store_freeze.marker()
    if m is None:
        say("no import is under way: nothing to do")
        return 0
    _no_way_back(m)
    with store_freeze.hold(m.get("why") or WHY, resources.lock) as h:
        source, stage = h.marker.get("source") or HOME, h.marker.get("stage")
        if stage not in (None, "quiet", "list", "copy"):        # before "load" no row was written: no need for the server
            if imported(source) and not _open(source):
                raise store.StoreError("the rows are saved already: `ccbridge store import` again finishes it; nothing was changed")
        _undo(h.marker)
        h.lift()
    say("the import was taken back: the marker is gone, the files are the truth as before")
    return 0


# --- the way back ------------------------------------------------------------------------------------------------------
def export(dest, say=print):
    """`ccbridge store export DIR`: the old layout of the whole store, into an empty folder."""
    from . import store_back
    return store_back.export(dest, say)
