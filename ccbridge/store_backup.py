# -*- coding: utf-8 -*-
"""The store's backup (docs/design/STORE.md 8): `ccbridge store backup | check | dump`, and doctor's rows about it.

Barman runs in the second container of the server's compose file. It sees the server's socket, the password's file and its own folder on
the backup disk, never `data/`. `backup` is the one command that starts it, gives it a new place in the server's log when the old one is
lost, and takes a base backup. `dump` is the second format for the nightly restic run. The restore drill: `store_drill`.

`H/store/backup.json` {"to", "made", "gap", "drill": {"at", "ok", "text"}} exists once `backup` ran: without it nothing here looks at Docker.
"made": the folder that got a base backup; "gap": the log has a hole that no full copy and no word to Ve followed yet; "older",
"looked": `store_older`. All that changes something holds `H/store/backup.lock`, so the timers (`autostart_timers`) never overlap."""
import contextlib
import datetime
import fcntl
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import time

from . import cli_store, config, jobs, logs, store, store_migrate

BACKUP, RESTIC = "/backup/postgres", "/etc/restic-excludes"
FILES = ("Dockerfile", "barman.conf", "run.sh", "drill.sh")         # deploy/postgres/barman/: what the image is made of
SUPER = ("-u", "postgres")                      # `docker exec`: the image's own user, on the socket only the container has
DUMPS = 2                                       # kept from before migrations
STREAM_S = 60                                   # for pg_receivewal to connect, and to confirm a moment of the log
LONG_S = 2 * 3600                               # a base backup, a dump, a drill
FULL_DAYS = 7                                   # a full base backup on Sundays, or when the last one is older
LATE_H, DRILL_DAYS = 26, 40                     # doctor: a backup or dump, a drill older than this
FREE_LOW, FREE_MIN = 25e9, 5e9                  # doctor: bytes left on the backup disk
AGAIN = "ccbridge store backup"
# barman's own rules ask for these four besides the roles of 6.1; as the superuser, in the database `postgres`
GRANTS = """GRANT EXECUTE ON FUNCTION pg_switch_wal(), pg_create_restore_point(text), pg_backup_start(text, boolean),
  pg_backup_stop(boolean) TO barman"""
SLOT = """SELECT s.slot_name IS NOT NULL, coalesce(s.active, false), coalesce(s.wal_status = 'lost' OR s.invalidation_reason IS NOT NULL, false),
  coalesce(pg_wal_lsn_diff(pg_current_wal_lsn(), s.restart_lsn), 0)::bigint,
  (SELECT setting::bigint * 1048576 FROM pg_settings WHERE name = 'max_slot_wal_keep_size')
  FROM (SELECT 1) one LEFT JOIN pg_replication_slots s ON s.slot_name = 'barman'"""

# --- where it is -------------------------------------------------------------------------------------------------------
def settings():
    """`H/store/backup.json`, {} before the first `store backup`."""
    d = jobs.read_json(store.folder() / "backup.json", {})
    return d if isinstance(d, dict) else {}


def save(**new):
    jobs.write_json(store.folder() / "backup.json", dict(settings(), **new))


def folder_of(to=None):
    return os.path.realpath(os.path.expanduser(to or settings().get("to") or os.path.join(BACKUP, "barman")))


def _source(name):
    return cli_store.source(os.path.join("barman", name)).read_text(encoding="utf-8")


def tag():
    """The image's tag: other files, another server version or another user id make another image."""
    return hashlib.sha256("\0".join([str(os.getuid())] + [_source(f) for f in FILES]).encode()).hexdigest()[:12]


def env_text(stack, to=None):
    """The stack's .env."""
    return (f"STORE_UID={os.getuid()}\nSTORE_GID={os.getgid()}\nCOMPOSE_PROJECT_NAME={cli_store.project(stack)}\n"
            f"STORE_BACKUP={folder_of(to)}\nSTORE_BARMAN_PASS={os.path.realpath(store.folder())}/barman.pass\nSTORE_BARMAN_TAG={tag()}\n")


def backup_text():
    """One sentence on what is missing for the backup, or ""."""
    base = os.path.dirname(folder_of()) if settings() else BACKUP
    missing = [] if os.path.isdir(base) else [f"the folder {base}"]
    try:
        with open(RESTIC, encoding="utf-8") as fh:
            listed = f"{cli_store.STACK}/data" in fh.read().split()
    except OSError:
        listed = False
    if not listed:
        missing.append(f"the line {cli_store.STACK}/data in {RESTIC}")
    return f"no backup yet, missing: {' and '.join(missing)} (docs/design/STORE.md 8.1, needs sudo)" if missing else ""


def state_text():
    """`store setup` and `store status`: one line."""
    from . import corehome
    if corehome.account():
        return "root's timers take it: ccbridge store check"
    return backup_text() or (f"in {folder_of()}: ccbridge store check" if settings() else f"not started: {AGAIN}")


@contextlib.contextmanager
def alone():
    """One backup, drill or dump at a time. Not `jobs.locked`: that is an innermost lock, and this one is held for minutes."""
    fd = os.open(store.folder() / "backup.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def say(kind, text):
    """A line for Ve; when it cannot be written, that is printed."""
    try:
        logs.write(text[:logs.MSG_CHARS], repo=str(config.repo_root()), level="info" if kind == "milestone" else "error",
                   source="ccbridge", kind=kind)
    except (logs.LogError, store.StoreError, OSError) as e:
        print(f"not in the log ({e}): {text}")


# --- the two containers ------------------------------------------------------------------------------------------------
def sql(stack, text, db="postgres", what="asking the server", timeout=60):
    """The superuser's psql inside the server's container; the SQL goes in as input."""
    return cli_store._run(cli_store._compose(stack, "exec", "-T", *SUPER, "postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-h",
                                             "/run/superuser", db), what, timeout, input=text)


def barman(stack, *args, what=None, timeout=120):
    return cli_store._run(cli_store._compose(stack, "--profile", "backup", "exec", "-T", "barman", "barman", *args),
                          what or f"barman {args[0]}", timeout)


def slot(stack):
    """Barman's place in the server's log: {"there", "active", "lost", "behind", "limit"} (bytes; a limit below 0 is none)."""
    f = sql(stack, SLOT).strip().split("|")
    if len(f) != 5:
        raise store.StoreError(f"the server's answer about the backup's place was not understood: {cli_store._last(' '.join(f))}")
    return {"there": f[0] == "t", "active": f[1] == "t", "lost": f[2] == "t", "behind": int(f[3]), "limit": int(f[4])}


def _fit(stack, to):
    """Refuse a folder that would give Barman, or the drill's clearing up, the live server; and one whose copies are gone (no disk there)."""
    for own in {os.path.realpath(p) for p in (stack, os.path.join(stack, "data"), os.path.join(stack, "run"), store.folder())}:
        for f in (to, to + "-drill"):
            if os.path.commonpath([own, f]) in (own, f):
                raise store.StoreError(f"{to} cannot be the backup's folder: {f} and the store's own {own} must lie apart (--to DIR)")
    from . import store_older
    if store_older.refused(to):
        raise store_older.error(to)
    cfg = settings()
    if cfg.get("to") == to and not os.path.isdir(to) or cfg.get("made") == to and not glob.glob(
            os.path.join(glob.escape(to), "store", "meta", "*-backup.info")):
        raise store.StoreError(f"the backups in {to} are gone: is the backup disk mounted? If they are lost for good, begin anew in another "
                               f"folder: {AGAIN} --to DIR")


def _up(stack, to):
    """Barman's container, with its image and rights; what is there already stays."""
    from . import store_older
    _fit(stack, to)
    if not os.path.isdir(os.path.dirname(to)):
        raise store.StoreError(f"the folder {os.path.dirname(to)} is not there (is the backup disk mounted?); docs/design/STORE.md 8.1 makes it")
    compose = os.path.join(stack, "compose.yaml")
    if "\n  barman:\n" not in (cli_store._read(compose) or ""):
        raise store.StoreError(f"{compose} is from before the backup: ccbridge store setup"
                               + ("" if stack == cli_store.STACK else f" --dir {stack}") + f", then {AGAIN}")
    store.password("barman")                    # a plain file of ours, 0600, or an error
    os.makedirs(to, mode=0o700, exist_ok=True)
    os.chmod(to, 0o700)
    os.makedirs(os.path.join(stack, "barman"), exist_ok=True)
    for f in FILES:
        cli_store._put(os.path.join(stack, "barman", f), _source(f))
    cli_store._put(os.path.join(stack, ".env"), env_text(stack, to))
    sql(stack, GRANTS, what="the rights of the role barman")
    store_older.begin(to)
    cli_store._run(cli_store._compose(stack, "--profile", "backup", "up", "-d", "--no-deps", "barman"), "starting Barman", 900)


def _until_active(stack):
    """Wait until the server's log flows to Barman: two looks in a row, a receiver that is refused holds the place for a moment too.
    -> the last `slot`; its "active" may be False."""
    end, held = time.monotonic() + STREAM_S, False
    while True:
        with contextlib.suppress(store.StoreError):             # its own loop does the same each minute
            barman(stack, "cron", timeout=60)
        s = slot(stack)
        if s["active"] and held or s["lost"] or time.monotonic() > end:
            return s
        held = s["active"]
        time.sleep(1)


def _stream(stack, lost, had):
    """The log flows. `lost`: Barman's old place is gone (it was away too long, or the server is a restored one). True: a new one was made.
    A place that is there keeps the log until Barman is back: it is dropped only when the server said during this wait (not earlier: that may
    be repaired by now) that Barman's copy can never go on. `had`: there are older copies."""
    from . import store_older
    if not lost:
        began = time.time()
        s = _until_active(stack)
        if s["active"]:
            return False
        bad = store_older.complaints(stack, began) or []
        if any(store_older.OLDER.search(ln) for ln in bad):
            store_older.remember(stack, [folder_of()])
            raise store_older.error(folder_of())
        if s["there"] and not s["lost"] and not any(store_older.NEVER.search(ln) for ln in bad):
            why = f" ({cli_store._last(re.sub(r'^[^A-Z]*barman[.a-z_]* [A-Z]+: ', '', bad[-1]))})" if bad else ""
            raise store.StoreError(f"Barman does not follow the server's log{why}; the {s['behind'] / 1e6:.0f} MB that wait are kept. "
                                   "See: ccbridge store check")
    if had:
        save(gap=True)
    for left in (2, 1, 0):
        try:                                    # the container's own `barman cron` may come in between, it always does right after its start
            with contextlib.suppress(store.StoreError):         # it may not be running
                barman(stack, "terminate-process", "store", "receive-wal")
            if slot(stack)["there"]:
                barman(stack, "receive-wal", "--drop-slot", "store")
            barman(stack, "receive-wal", "--reset", "store")
            if _until_active(stack)["active"]:  # `create_slot = auto`: with a new place
                break
            raise store.StoreError("Barman got a new place in the server's log and still does not follow it: ccbridge store check")
        except store.StoreError:
            if not left:
                raise
            time.sleep(1)
    return True


def follow(stack, to):
    """Before a drill: Barman's container and image are this ccbridge's, and the log flows."""
    from . import store_older
    store_older.look(stack, to)
    if not slot(stack)["there"]:                # the container's start would make one, and `backup` never see the gap
        raise store.StoreError(f"Barman's place in the server's log is lost: {AGAIN}")
    _up(stack, to)
    if not _until_active(stack)["active"]:
        raise store.StoreError(f"Barman does not follow the server's log: {AGAIN}")


def cmd_backup(args):
    from . import store_older
    at = store.place()
    stack, to = at["stack"], folder_of(args.to)
    with alone():
        if args.drop_oldest:
            barman(stack, "delete", "store", "oldest", what="removing the oldest full backup", timeout=LONG_S)
            print(f"removed the oldest full backup with what builds on it; left: {len(store_older.catalogue(to, lenient=True))}")
            return 0
        store_older.back()
        _fit(stack, to)
        store_older.look(stack, to)
        old = store_older.catalogue(to)
        s, had = slot(stack), bool(old)              # before its container starts: that would make a missing slot itself
        lost = s["lost"] or had and not s["there"] or store_older.restored(stack, old)
        if lost and had:                        # on the disk first: a run that fails or is killed from here on leaves it to the next one
            save(to=to, gap=True)
        _up(stack, to)
        save(to=to)
        new = _stream(stack, lost, had)
        gap = bool(settings().get("gap"))
        new = new or gap
        fulls = [b["end"] for b in store_older.catalogue(to) if b["full"]]
        if new or not fulls:                    # barman refuses a base backup before it has filed a first piece of the log
            barman(stack, "switch-wal", "--force", "--archive", "--archive-timeout", str(STREAM_S), "store", what="fetching the log", timeout=120)
        today = datetime.date.today()
        full = (args.full or new or not fulls or time.time() - fulls[-1] > FULL_DAYS * 86400
                or today.weekday() == 6 and datetime.date.fromtimestamp(fulls[-1]) != today)
        barman(stack, "backup", *(() if full else ("--incremental", "last-full")), "--wait", "store", what="the base backup", timeout=LONG_S)
        b = next((b for b in reversed(store_older.catalogue(to)) if b not in old), None)
        if not b:
            raise store.StoreError(f"Barman ended without an error, but no new base backup is in {to}: ccbridge store check")
        save(made=to)
        store_older.look(stack, to)             # log of another history that waited until now
        if gap:
            say("milestone", "The backup of the task database had lost its place and was begun anew with a full copy; the hours in "
                             "between cannot be restored one by one.")
            save(gap=False)                     # after the word to Ve: rather twice than never
    print(f"base backup: {b['id']}, {'full' if b['full'] else 'incremental'}, in {to}")
    return 0


# --- the second format -------------------------------------------------------------------------------------------------
def _dump(stack, path, *argv, what):
    """The output of a program in the server's container as the file `path`: whole or not at all."""
    try:
        with os.fdopen(os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            p = subprocess.run(cli_store._compose(stack, "exec", "-T", *SUPER, "postgres", *argv), stdout=out, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, timeout=LONG_S)
            os.fsync(out.fileno())
        if p.returncode:
            raise store.StoreError(f"{what}: {cli_store._last(p.stderr.decode(errors='replace'))}")
        os.rename(path + ".tmp", path)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        raise store.StoreError(f"{what}: {type(e).__name__}") from None
    finally:
        if os.path.exists(path + ".tmp"):
            os.unlink(path + ".tmp")


def _dump_folder(stack):
    d = os.path.join(stack, "dump")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def cmd_dump(args):
    """Each database and the roles, for the nightly restic run: one file each, replaced whole."""
    stack = store.place()["stack"]
    with alone():
        d = _dump_folder(stack)
        dbs = sql(stack, "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate AND datname <> 'postgres' ORDER BY 1").split()
        for db in dbs:
            _dump(stack, os.path.join(d, f"{db}.dump"), "pg_dump", "-h", "/run/superuser", "-Fc", db, what=f"the dump of {db} failed")
        _dump(stack, os.path.join(d, "roles.sql"), "pg_dumpall", "-h", "/run/superuser", "--roles-only", what="the dump of the roles failed")
    print(f"dump: {', '.join(dbs)} and the roles in {d}")
    return 0


def before_migration(stack):
    """What `migrate` does first with a store that holds data: a dump, then a named restore point."""
    def go(version):
        d = _dump_folder(stack)
        path = os.path.join(d, f"before-migration-v{version}-{time.strftime('%Y%m%d-%H%M%S')}.dump")
        _dump(stack, path, "pg_dump", "-h", "/run/superuser", "-Fc", "factory", what="the dump before the migration failed, nothing was changed")
        cli_store._run(cli_store._compose(stack, "exec", "-T", *SUPER, "postgres", "psql", "-X", "-q", "-h", "/run/superuser", "-c",
                                          store_migrate.RESTORE_POINT % version, "factory"), "the restore point before the migration")
        old = sorted((f for f in os.listdir(d) if re.fullmatch(r"before-migration-v\d+-\d{8}-\d{6}\.dump", f)),
                     key=lambda f: f.rsplit("-", 2)[1:])
        for f in old[:-DUMPS]:
            os.unlink(os.path.join(d, f))
        print(f"dump: {path}")
    return go


# --- the timers' runs --------------------------------------------------------------------------------------------------
def by_timer(fn, args):
    """A timer's run: nobody reads its output, so a failure is an event, unless the drill has written it already (`told`)."""
    from . import store_drill
    try:
        return fn(args)
    except Exception as e:                      # a defect of ours too: its traceback is read by nobody
        if not getattr(e, "told", False):
            what = "monthly restore drill" if fn is store_drill.cmd_drill else "nightly backup"
            say("needs-ve", f"The {what} of the task database failed. What to look at: ccbridge store check")
        raise


# --- what is wrong -----------------------------------------------------------------------------------------------------
def _ago(at):
    h = max(0.0, time.time() - at) / 3600
    return f"{h:.0f} h ago" if h < 72 else f"{h / 24:.0f} days ago"


def _server_rows(stack, to):
    from . import store_older
    try:
        if store_older.refused(to) or to in store_older.found(stack, to)[0]:
            yield "FAIL", "Barman", str(store_older.error(to))
            return
    except store_older.Unreadable as e:
        yield "FAIL", "files", str(e)
    except store.StoreError:                    # a server that does not answer: "log" says it
        pass
    try:
        said = barman(stack, "-f", "json", "check", "store", timeout=60)
    except store.StoreError as e:
        said = str(e)
        yield "FAIL", "Barman", f"{said}; {AGAIN}" if "is not running" not in said else f"its container does not run: {AGAIN}"
    else:
        try:
            found = json.loads(said[said.index("{"):])["store"]
            bad = [f"{k.replace('_', ' ')}{' (' + v['hint'] + ')' if v.get('hint') else ''}" for k, v in found.items() if v["status"] != "OK"]
            yield ("FAIL", "Barman", f"{', '.join(bad)}: {AGAIN}") if bad else ("OK", "Barman", f"{len(found)} checks passed")
        except (ValueError, KeyError, TypeError, AttributeError):
            yield "FAIL", "Barman", f"its answer was not understood: {cli_store._last(said)}"
    try:
        s = slot(stack)
    except store.StoreError as e:
        yield "FAIL", "log", str(e)
        return
    mb = f"{s['behind'] / 1e6:.0f} MB" + (f" of at most {s['limit'] / 1e6:.0f}" if s["limit"] >= 0 else "")
    if s["lost"] or not s["there"]:
        yield "FAIL", "log", f"Barman's place in the server's log is lost, new changes are not copied: {AGAIN} (a new place and a full copy)"
    elif not s["active"]:
        yield "WARN", "log", f"nobody fetches the server's log, {mb} wait: {AGAIN}"
    elif settings().get("gap"):
        yield "WARN", "log", f"followed again after a gap, but no full copy was made since: {AGAIN}"
    else:
        yield "WARN" if 0 <= s["limit"] < 2 * s["behind"] else "OK", "log", f"followed, {mb} wait"


def rows():
    """[(level, name, text)]: Barman, its place in the server's log, the ages of backup, dump and drill, the disk, the timers. A bad row
    names its one command."""
    from . import corehome, store_older, store_rootcopy
    if corehome.account():                      # root's timers take them then, and no person has Docker
        yield from store_rootcopy.rows()
        return
    stack, to, cfg = store.place()["stack"], folder_of(), settings()
    yield from _server_rows(stack, to)
    last = (store_older.catalogue(to, lenient=True) or [None])[-1]
    late = not last or time.time() - last["end"] > LATE_H * 3600
    yield "WARN" if late else "OK", "base backup", (f"the last one ended {_ago(last['end'])}" if last else "none yet") + (f": {AGAIN}" if late else "")
    try:
        free = shutil.disk_usage(to).free
        low = free < FREE_LOW
        yield ("FAIL" if free < FREE_MIN else "WARN" if low else "OK", "folder", f"{to}, {free / 1e9:.0f} GB free"
               + (f": {AGAIN} --drop-oldest" if low else ""))
    except OSError as e:
        yield "FAIL", "folder", f"{to}: {e.strerror} (is the backup disk mounted?): {AGAIN}"
    try:
        made = os.stat(os.path.join(stack, "dump", "roles.sql")).st_mtime          # the last file of each run
    except OSError:
        made = None
    late = made is None or time.time() - made > LATE_H * 3600
    yield "WARN" if late else "OK", "dump", ("none yet" if made is None else f"made {_ago(made)}") + (": ccbridge store dump" if late else "")
    d = cfg.get("drill") or {}
    if d.get("ok") is False:
        yield "FAIL", "restore drill", f"failed {_ago(d['at'])}: {d['text']}: ccbridge store drill"
    elif not d or time.time() - d["at"] > DRILL_DAYS * 86400:
        yield "WARN", "restore drill", ("none yet" if not d else f"the last one was {_ago(d['at'])}") + ": ccbridge store drill"
    else:
        yield "OK", "restore drill", f"{_ago(d['at'])}: {d['text']}"
    from . import autostart_timers
    yield autostart_timers.row()


def doctor_rows(cfg, row):
    """Rows of `doctor`. With the store off and no backup begun: none."""
    from . import corehome
    if not corehome.account() and not settings():
        if store.enabled(cfg):
            row("WARN", "store backup", state_text())
        return
    if settings() and (missing := backup_text()):
        row("WARN", "store backup", missing)
    try:
        for level, name, text in rows():
            row(level, f"store backup: {name}", text)
    except (store.StoreError, OSError) as e:
        row("FAIL", "store backup", str(e))


def cmd_check(args):
    from . import corehome
    if not corehome.account() and not settings():
        raise store.StoreError(state_text())
    bad = 0
    for level, name, text in rows():
        print(f"{level:<4} {name}: {text}")
        bad |= level != "OK"
    return int(bad)
