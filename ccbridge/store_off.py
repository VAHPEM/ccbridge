# -*- coding: utf-8 -*-
"""`ccbridge store off [--keep PATH]` (docs/design/STORE.md 4, "The way back"): the state goes from the store back into files, which are the truth then.

The steps: freeze, quiet, spool, export, swap, switch. The marker is `store_freeze`'s, its `why` tells it from an import's. Until `config store=off` the store is the truth and
nobody reads the files, so a refusal takes the marker away wherever it comes; a crash leaves it, and the same command begins again at "quiet":

- the export is made anew, in `H/replaced-<date>.new/`; an older one goes;
- a file in the home that has the content of its export is swapped already (or was never another), so it stays where it is;
- **nothing is deleted**: an original with another content, or without an export, moves to `H/replaced-<date>/`, a new folder (`-2` ...) each time;
- once `config store=off` is saved only the marker is left.
A file in the spool that cannot be taken in stops it by name; `--keep` moves it to the `replaced-` folder, with a `decision` event. What arrives in the spool
after that step is seen before the switch, and once more after it: then all of it is done again from that step on. What the next `ccbridge store import`
does with the files is `store_again`."""
import contextlib
import errno
import hashlib
import os
import re
import shutil
import uuid

from . import config, jobs, resources, store, store_back, store_brake, store_export, store_files, store_freeze, store_import, store_intake, store_load, store_people
from . import store_door_switch, store_load_more, store_quiet, store_spool
from .store_load import Stop

WHY = store_freeze.OFF
HOME = store_import.HOME
NO_LINKS = (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS, errno.EMLINK)
NEW = re.compile(r"replaced-\d{4}-\d\d-\d\d(-\d+)?\.new")
BRAKE = ("pause.json", "stopall.json")
ROUNDS = 5                      # how often something may arrive in the spool behind the look


def _at(step):
    """`store off` has reached `step`: the tests kill it there."""


def _step(h, name):
    h.stage(name)
    _at(name)


def _home():
    return os.path.realpath(config.home())


def run(keep=(), say=print):
    """-> the exit code; StoreError: the store is on as before."""
    config.refuse_forbidden_home("take out of the store", store.StoreError)
    old = store_freeze.marker()
    if old is not None and old.get("why") != WHY:
        raise Stop(f"`{old.get('why') or store_import.WHY}` is not finished: end that one first; nothing was changed")
    if old is None and not store.enabled():
        say("the store is off already: the files are the truth, nothing was changed")
        return 0
    if store.enabled():
        try:
            with store.reader():
                pass
        except store.Down as e:
            raise store.Down(f"{e}; nothing was changed. If its data is lost, restore the backup first (docs/design/STORE.md 8), then `{WHY}`: what waits in the "
                             "spool must still get in") from None
    with store_freeze.hold(WHY, resources.lock) as h:
        aside = []
        h.marker.setdefault("run", uuid.uuid4().hex)            # of this way back and those that finish it: `since` has only seconds
        try:
            if store.enabled() or _late():
                name = _back(h, keep, say, aside)
            else:
                name = store_back.last()[1] or store_back.today(_home(), "replaced")
                say("all but the last step was done before")
        except BaseException as e:
            if isinstance(e, Exception) and store.enabled():
                h.lift()                                        # the store is the truth as before, whatever lies in the files
                if aside:
                    say(f"--keep has moved {', '.join(aside)} out of the spool before this: put it back there if the store is to take it in after all")
            raise
        _halves(name)
        _at("done")
        h.lift()
    say("done: the store is off, the files are the truth. Its rows stay as they are; `ccbridge store import` takes in what changes from now on")
    return 0


def _halves(name):
    """The brake's private halves are in `pause.json` and `stopall.json` again. Left here, the next import would keep them for its own."""
    there = [f.name for f in (store_brake._path(store_load_more.spec(p), "private", store_load.WHO) for p in BRAKE) if os.path.lexists(f)]
    new = store_back.today(_home(), "replaced")
    for f in there:                                             # each by itself: `store import --keep` reads the folder `name` alone
        taken = os.path.lexists(os.path.join(_home(), name, f)) # a run that died had put it aside, the next one made it again: the first one stays
        _aside(new if taken else name, f)


def _back(h, keep, say, aside):
    """-> the name of the folder for what is replaced; `aside`: gets what `--keep` moved"""
    if not store.enabled():                                     # something arrived behind the switch of one that died
        store_import.halves(_home())                            # it may have moved them away already
        config.save({"store": "on"}, defaults=False)
    _step(h, "quiet")
    busy = store_quiet.running()
    if busy:
        raise Stop(f"{'; '.join(busy[:5])}{f'; and {len(busy) - 5} more' if len(busy) > 5 else ''}: nothing was changed. Wait for the end, or "
                   "`ccbridge stopall` first")
    for _ in range(ROUNDS):
        name = store_back.today(_home(), "replaced")
        _step(h, "spool")
        kept = _spool(keep)
        _step(h, "export")
        files, authors = _export(name, keep)
        for base, why in kept:                                  # only now: up to here a refusal has changed nothing
            _keep(name, base, why)
            aside.append(f"{name}/spool/{store_files.show(base)}")
            say(f"{store_files.show(base)} was not taken in: it lies in {name}/spool/")
        _step(h, "swap")
        moved = _swap(name, files)
        if moved:
            say(f"{moved} original files moved to {os.path.join(_home(), name)}")
        _step(h, "switch")
        if _late():
            continue
        _said(h, len(files))
        _at("said")
        door = {"door": "on"} if store_door_switch.switched(config.load()) else {}         # it is the way to a store that is on, refused without one
        config.save(dict({"store": "off", "store_off": f"{h.marker['run']} {name}"}, **dict.fromkeys(door, "off"), **authors), defaults=False)
        _at("off")
        if not _late():
            say(f"{len(files)} files are the state again")
            if door:
                say("config door is off as well: after the next `ccbridge store import`, `ccbridge config door=on` opens it again")
            return name
        config.save({"store": "on", **door}, defaults=False)
    raise Stop("something arrives in the spool all the time: wait until it is quiet, then do it again")


# --- the spool ---------------------------------------------------------------------------------------------------------
def _late():
    """Is there something in the spool, or a change of the brake, that no row has yet?"""
    files, odd = store_spool._listed()
    return bool(files) or any(not x.startswith(".") for x in odd) or any(store_brake.waiting(store_load_more.spec(p)) for p in BRAKE)


def _brake(x):
    """The brake's document that `--keep x` names, or None."""
    p = os.path.relpath(os.path.realpath(os.path.expanduser(x)), _home()) if os.path.dirname(x) else x
    return p if p in BRAKE else None


def _spool(keep):
    """Takes in what waits; moves nothing. -> [(name, why)] of the files `--keep` names"""
    out, kept = store_spool.take(store.writer("ccbridge")), []
    refused = dict(out["refused"])
    for x in dict.fromkeys(keep):
        if _brake(x):                                           # `_export` asks for it
            continue
        base = os.path.basename(x)
        if x != base and os.path.realpath(os.path.dirname(os.path.abspath(os.path.expanduser(x)))) != os.path.realpath(store_spool.folder()):
            raise Stop(f"--keep {store_files.show(x)}: not a file of the spool; nothing was changed")
        if base in refused:
            kept.append((base, refused.pop(base)))
        elif not os.path.lexists(store_spool.folder() / base) and not _kept(base):
            raise Stop(f"--keep {store_files.show(x)}: there is no such file in the spool, and it was not taken in now; nothing was changed")
    if refused:
        first = next(iter(refused))
        raise Stop(f"{len(refused)} file(s) in the spool cannot be taken in: " + "; ".join(f"{store_spool.folder() / store_files.show(x)}: {why}" for x, why in list(
            refused.items())[:5]) + f". The store stays on, nothing was changed. `{WHY} --keep {store_files.show(first)}` goes on without it")
    if out["later"]:
        raise Stop(f"the spool is not in yet: {out['later']}; the store stays on, do it again")
    store_intake.take_now(store.writer("ccbridge"))
    for p in BRAKE:
        s = store_load_more.spec(p)
        if store_brake.waiting(s):                              # a Stop all without the store: its document waits in a file
            with jobs.locked(config.home() / p.replace(".json", ".lock")):
                store_brake.update(s, lambda d: None)
    return kept


def _kept(base):
    """Did a run that died move it before?"""
    return any(os.path.lexists(os.path.join(_home(), d, "spool", base)) for d in os.listdir(_home()) if d.startswith("replaced-"))


def _decided(what, text):
    ref = "store-off:keep:" + hashlib.sha256(what.encode("utf-8", "backslashreplace")).hexdigest()[:32]
    with store.writer("ccbridge").transaction() as tx:
        if tx.one("SELECT 1 FROM events WHERE ref = %(r)s", {"r": ref}) is None:
            tx.event("decision", "orchestrator", f"store off --keep: {text}"[:500], trust="orchestrator", level="warn", ref=ref)


def _keep(name, base, why):
    _decided(f"{base} {name}", f"{store_files.show(base)[:200]} of the spool was not taken in ({why[:150]}): it lies in {name}/spool/")
    _aside(name, "spool/" + base)


# --- export ------------------------------------------------------------------------------------------------------------
def _full(e):
    return isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT)


def _export(name, keep=()):
    """The old layout in `<name>.new/`, proved; its hashes into `imports`. -> ({path: File}, what config takes over)"""
    home = _home()
    for d in os.listdir(home):
        if NEW.fullmatch(d):
            shutil.rmtree(os.path.join(home, d))
    odd = store_files.listing(home).odd
    if odd:
        raise Stop("these are no plain files that can be read, so they cannot be moved away: " + ", ".join(map(store_files.show, odd[:20])) + "; nothing was changed")
    dest = os.path.join(home, name + ".new")
    try:
        with store.reader() as r:
            live = store_back.read(r)
            old = config.load()["people"]
            people = store_people.old_authors(r, old)
        short = [p for p in live.short if p not in map(_brake, keep)]
        if short:
            raise Stop(f"{' and '.join(short)}: the command of some stopped background work is nowhere (its private file is missing), so that work could not be started "
                       f"again from the files; nothing was changed. `{WHY} --keep {short[0]}` goes on without it")
        store_back.write(live, dest, home)
        os.sync()
        _at("written")
        files, rows = _prove(live, dest)
        for p in live.short:
            _decided(f"{p} {name}", f"{p} is written without the command of some stopped background work, which is nowhere")
        _note(live.had, files, rows)
    except BaseException as e:
        shutil.rmtree(dest, ignore_errors=True)
        if _full(e):
            raise Stop("there is no room on the disk for the old layout beside the files that are there: nothing was changed. Make room, then do it again") from None
        raise
    _at("proved")
    return files, {"people": people} if people and people != old else {}


def _prove(live, dest):
    """What lies in `dest` is what the rows say, and an import could take it in. -> ({path: File}, {path: rows})"""
    ls = store_files.listing(dest)
    files = ls.of("table")
    bad = sorted(set(live.files) ^ set(files)) or ls.unknown + ls.odd
    if not bad:
        read = store_files.reader(dest, files)
        live.files["repos.json"] = {"repos": {k: {x: y for x, y in r.items() if x != "import"} for k, r in live.files.get("repos.json", {"repos": {}})["repos"].items()}}
        bad = store_export.compare(files, read, live)[1]
    if bad:
        raise Stop(f"{len(bad)} file(s) of the old layout are not what the store has: nothing was changed: " + ", ".join(map(store_files.show, bad[:20])))
    try:
        l = store_load.Load(HOME, files, read, store_files.panes(_home()))
        store_import.prove(l, l.rows, files, read)
    except Stop as e:
        raise Stop("the next import could not take the old layout in again, so nothing was changed: " + str(e).replace("nothing was imported: ", "")
                   .replace("nothing was imported, ", "")) from None
    return files, l.n


def _note(had, files, rows):
    """`imports` gets a new revision for each file with another content, and for each that is none any more."""
    new = [{"path": p, "rev": had[p]["rev"] + 1 if p in had else 1, "sha256": f.sha, "bytes": f.bytes, "rows": rows[p], "target": f.kind}
           for p, f in files.items() if p not in had or had[p]["sha256"] != f.sha or had[p]["target"] != f.kind]
    new += [{"path": p, "rev": x["rev"] + 1, "sha256": "", "bytes": 0, "rows": 0, "target": store_back.GONE}
            for p, x in had.items() if p not in files and x["target"] != store_back.GONE]
    with store.writer("ccbridge").transaction() as tx:
        store_import.note(tx, new)


# --- swap and switch ---------------------------------------------------------------------------------------------------
def _aside(name, p):
    """The file `p` of the home into `<name>/`, never over one that is there."""
    to = os.path.join(_home(), name, p)
    if os.path.lexists(to):
        raise Stop(f"{store_files.show(p)} lies in {name}/ already: nothing was overwritten")
    _folder(os.path.dirname(to))
    os.rename(os.path.join(_home(), p), to)


def _folder(path):
    if not os.path.isdir(path):
        _folder(os.path.dirname(path))
        with contextlib.suppress(FileExistsError):
            os.mkdir(path, 0o700)


def _place(new, at, p, folder):
    """`new` to `at`, never over a file that came there meanwhile."""
    try:
        os.link(new, at)
    except OSError as e:
        if os.path.lexists(at):
            shutil.rmtree(folder)
            raise Stop(f"{store_files.show(p)} was written while the files were put in place (a pane with old code that does not know the freeze?): it was left as it is; "
                       "the store stays on, do it again") from None
        if e.errno not in NO_LINKS:
            raise
        os.rename(new, at)                                      # a file system without hard links
    else:
        os.unlink(new)


def _swap(name, files):
    """-> how many originals moved"""
    home, moved = _home(), 0
    new, there = os.path.join(home, name + ".new"), store_files.listing(home).of("table")
    for p in sorted(set(there) | set(files)):
        at = os.path.join(home, p)
        if p in there and p in files and there[p].sha == files[p].sha:
            if not files[p].mode & 0o222:
                os.chmod(at, there[p].mode & ~0o222)
            continue
        if p in there:
            _aside(name, p)
            moved += 1
            _at("moved away")
        if p in files:
            _folder(os.path.dirname(at))
            _place(os.path.join(new, p), at, p, new)
        _at("swapped")
    os.sync()
    shutil.rmtree(new)
    now = store_files.listing(home).of("table")
    bad = sorted(p for p in set(now) | set(files) if p not in now or p not in files or now[p].sha != files[p].sha)
    if bad:
        raise Stop(f"{len(bad)} file(s) changed while they were put in place (a pane with old code that does not know the freeze?): " + ", ".join(
            map(store_files.show, bad[:20])) + "; the store stays on, do it again")
    return moved


def _said(h, n):
    ref = f"store-off:{h.marker['run']}"
    with store.writer("ccbridge").transaction() as tx:
        if tx.one("SELECT 1 FROM events WHERE ref = %(r)s", {"r": ref}) is None:
            tx.event("system", "ccbridge", f"store off: {n} files are the state from now on", ref=ref)
