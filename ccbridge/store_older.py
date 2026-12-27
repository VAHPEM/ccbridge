# -*- coding: utf-8 -*-
"""A server that is older than its backup: an old copy of its files was put back (docs/design/STORE.md 8).

It writes other log under names that Barman's folder has already. At first the server refuses Barman; once its log has grown past the folder's
it is taken again, and copies made from then on in that folder cannot be restored. So `look` runs before each backup and drill, a folder found
so is remembered in `H/store/backup.json` and refused from then on, and Barman is stopped, which else tries each minute.
"older": {folder: the ids of its copies then}. By them it is known again: a disk that is away looks like a folder emptied by hand, so nothing
is forgotten because a folder is not there. "looked": the moment up to which the log of Barman's container is read."""
import contextlib
import datetime
import glob
import hashlib
import os
import re
import time

from . import cli_store, store, store_backup

ANY = "*"                                       # among the ids: the folder had no copy that could be seen, so any content is the old one
MARK = "refused-older-server"                    # with ANY, a file beside the content: it comes back with the disk, and goes when the folder is emptied by hand
GONE = "gone"                                   # among them: its disk was away then, so an empty folder is no new one until its copies were seen

# the server's words, by pg_receivewal. It can give the piece that Barman's folder ends with never again: removed, or of a history it left
NEVER = re.compile(r"WAL segment \w+ has already been removed|is not in this server's history")
# the folder is ahead of the server, or ends in a timeline that the server does not have (a restore in earnest was undone)
OLDER = re.compile(r"is ahead of the WAL flush position of this server|starting timeline \d+ is not present in the server")
# the server's own piece of that name: its hash, "" when it has none, or "ahead" when it has not come so far. Only on the same timeline: a
# restored server is on a new one, and may take the folder on
SAME = """SELECT CASE WHEN left(now, 8) <> left('{n}', 8) THEN '' WHEN now COLLATE "C" < '{n}' THEN 'ahead'
  ELSE coalesce(encode(sha256(pg_read_binary_file('pg_wal/{n}', 0, {size}, true)), 'hex'), '') END
  FROM (SELECT pg_walfile_name(pg_current_wal_lsn()) AS now) w"""


class Unreadable(store.StoreError):
    """A piece of the log on the backup disk cannot be read."""


def complaints(stack, since):
    """The errors in the log of Barman's container since a moment, oldest first; the receiver's own words, if there are any. None: not read."""
    try:
        said = cli_store._run(cli_store._compose(stack, "--profile", "backup", "logs", "--no-log-prefix", "--since", f"{since:.3f}", "barman"), "its log", 60)
    except store.StoreError:
        return None
    bad = [ln for ln in said.splitlines() if re.search(r"\b(ERROR|CRITICAL|FATAL|error):", ln)]
    return [ln for ln in bad if " error: " in ln and not ln.endswith("error: disconnected")] or bad


def _other_log(stack, to):
    """Barman got a piece whose name it had with other content (with nothing in `streaming/` it asks from its place in the server's log, and is
    never refused). Or the newest whole piece in the folder is not the server's own: Barman's place keeps the server's since the last one it
    confirmed, so an older copy of the files still has its own piece of that name, or has not written it yet."""
    d = os.path.join(glob.escape(to), "store")
    if glob.glob(os.path.join(d, "errors", "*.duplicate")):
        return True
    names = {os.path.basename(p): p for p in glob.glob(os.path.join(d, "wals", "*", "*")) + glob.glob(os.path.join(d, "streaming", "*"))
             if re.fullmatch("[0-9A-F]{24}", os.path.basename(p))}
    if not names:
        return False
    n, h = max(names), hashlib.sha256()
    try:
        with open(names[n], "rb") as fh:
            for part in iter(lambda: fh.read(1 << 20), b""):
                h.update(part)
            size = fh.tell()
    except FileNotFoundError:                   # Barman files it at this moment: it is being followed
        return False
    except OSError as e:
        raise Unreadable(f"{names[n]} cannot be read ({e.strerror}): is the backup disk failing? Begin anew in another folder: "
                         f"{store_backup.AGAIN} --to DIR") from None
    own = store_backup.sql(stack, SAME.format(n=n, size=size), what="comparing the log with the backup's").strip()
    return own not in ("", h.hexdigest())


def found(stack, to):
    """-> (the folders, of `to` and the one Barman has now, that hold log this server never wrote; was the container's log read). Changes
    nothing. Unreadable: a piece in `to`; in a folder that is only being left it does not matter."""
    cfg, out = store_backup.settings(), set()
    now = cfg.get("to")
    for f in {to, now} - {None}:
        try:
            if _other_log(stack, f):
                out.add(f)
        except Unreadable:
            if f == to:
                raise
    said = complaints(stack, cfg.get("looked", 0)) if now else []
    if any(OLDER.search(ln) for ln in said or []):
        out.add(now)
    return out, said is not None


def restored(stack, copies):
    """The server is in a newer timeline than the newest base backup: it was restored, and Barman may follow it without a word on the gap."""
    now = store_backup.sql(stack, "SELECT 'timeline ' || left(pg_walfile_name(pg_current_wal_lsn()), 8)", what="the server's timeline").split()
    return len(now) == 2 and bool(copies) and 0 < copies[-1]["timeline"] < int(now[1], 16)


def catalogue(to, lenient=False):
    """The finished base backups, oldest first: [{"id", "end", "full", "timeline"}], from Barman's own files, so also while it is away. What cannot
    be read is an error: taken for no copy, a gap in the log would pass for a first begin. `lenient`, to show them: it is left out."""
    out, p = [], os.path.join(to, "store", "meta")
    try:
        for p in [os.path.join(p, n) for n in sorted(os.listdir(p)) if n.endswith("-backup.info")]:
            try:
                text = cli_store._read(p)
                if text is None:                # removed meanwhile
                    continue
                d = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)
                if not d.get("status"):         # Barman writes one from the start: the file is empty or cut short
                    raise ValueError("no status")
                if d["status"] == "DONE":
                    out.append({"id": os.path.basename(p)[:-len("-backup.info")], "full": d.get("parent_backup_id", "None") == "None",
                                "timeline": int(d.get("timeline", 0)), "end": datetime.datetime.fromisoformat(d.get("end_time", "")).timestamp()})
            except (OSError, ValueError):
                if not lenient:
                    raise
    except FileNotFoundError:                   # no copy was begun
        pass
    except (OSError, ValueError) as e:
        if not lenient:
            raise store.StoreError(f"{p} cannot be read ({getattr(e, 'strerror', None) or 'damaged'}): is the backup disk "
                                   f"failing? Else begin anew in another folder: {store_backup.AGAIN} --to DIR") from None
    return out


def _copies(to):
    return [os.path.basename(p)[:-len("-backup.info")] for p in glob.glob(os.path.join(glob.escape(to), "store", "meta", "*-backup.info"))]


def _filled(to):
    return bool(glob.glob(os.path.join(glob.escape(to), "store", "*")))


def refused(to):
    """Known as ahead of the server, and its content of then is there: emptied by hand it is a new folder."""
    older = store_backup.settings().get("older", {})
    ids = older.get(to, [])
    return to in older and os.path.lexists(_mark(to)) or GONE in ids or not set(ids).isdisjoint(_copies(to)) or ANY in ids and _filled(to)


def _mark(to):
    return os.path.join(to, "store", MARK)


def _put_mark(folders):
    """`begin` forgets ANY for an empty mount point: with this file the disk says it again when it is back."""
    for f in folders:
        if _filled(f) and not os.path.lexists(_mark(f)):
            with contextlib.suppress(OSError), open(_mark(f), "w", encoding="utf-8") as fh:     # a disk that takes no file: refused by ANY as before
                fh.write("The PostgreSQL server is older than this backup, which cannot go on here: ccbridge store backup --to DIR\n")


def _now(to):
    """What `to` is known by from now on. One that is known already and is empty now was emptied by hand, or is as it was: the same complaint
    read a second time is no new sign (GONE would refuse it for good)."""
    if store_backup.settings().get("older", {}).get(to):
        return _copies(to) or [ANY] * _filled(to)
    return _copies(to) or [ANY if _filled(to) and store_backup.settings().get("made") != to else GONE]


def back():
    """Before a backup, into any folder: one whose disk was away and is there again is known by its copies, one without copies by MARK."""
    older = store_backup.settings().get("older", {})
    _put_mark(f for f, ids in older.items() if ANY in ids)
    seen = {f: sorted({*ids, *_copies(f)} - {GONE}) for f, ids in older.items() if GONE in ids and _copies(f)}
    if seen:
        store_backup.save(older={**older, **seen})


def begin(to):
    """Barman is about to start in `to`, which is not refused, so it is empty or this server's: what is made in it from now on is new, also
    when the first copy fails. The ids of older copies stay, the disk with them may come back."""
    older = store_backup.settings().get("older", {})
    if ANY in older.get(to, []):
        store_backup.save(older={**older, to: [i for i in older[to] if i != ANY]})


def error(to):
    return store.StoreError(f"the server is older than its backup (an old copy of its files was put back?), so {to} cannot take its log. "
                            f"The backups in it stay; begin anew in another folder: {store_backup.AGAIN} --to DIR")


def remember(stack, folders, **more):
    """On the disk first, then Barman is stopped, if it is one of these that it has: the next `store backup --to` starts it with the new one."""
    cfg = store_backup.settings()
    older = cfg.get("older", {})
    older = {**older, **{f: sorted({*older.get(f, []), *_now(f)}) for f in folders}}
    store_backup.save(older=older, **more)
    _put_mark(f for f in folders if ANY in older[f])
    if cfg.get("to") in folders:
        with contextlib.suppress(store.StoreError):         # refused it is in any case
            cli_store._run(cli_store._compose(stack, "--profile", "backup", "stop", "barman"), "stopping Barman", 120)


def look(stack, to):
    """Before anything is done with the folder `to`, and after a copy: StoreError when it is ahead of the server."""
    began = time.time()
    folders, read = found(stack, to)
    looked = {"looked": began} if read else {}  # what was not read is read the next time
    if folders:
        remember(stack, folders, **looked)
    elif store_backup.settings():               # its file is the sign that a backup was begun
        store_backup.save(**looked)
    if refused(to):
        raise error(to)
