# -*- coding: utf-8 -*-
"""`ccbridge store drill`: the proof that the store's backup can be read back (docs/design/STORE.md 8).

A moment of the live server is named and its rows are counted (`moment`); the copy is restored up to that moment in a container of its
own, which has the copy read-only, a temporary folder, no network and neither the live server's socket nor its `data/`
(deploy/postgres/barman/drill.sh); there the same rows are counted, every table and index is checked, and all is removed. The result is
an event (`milestone` or `needs-ve`) and doctor's row (`H/store/backup.json`)."""
import contextlib
import glob
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time

from . import cli_store, store, store_backup, store_older

TABLES = """FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind = 'r' AND c.relpersistence = 'p'
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')"""
COUNTS = f"""SELECT format('%I.%I', n.nspname, c.relname) || '|' ||
  (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text {TABLES} ORDER BY 1;
SELECT 'newest event|' || (xpath('/row/c/text()', query_to_xml('SELECT coalesce(max(id), 0) AS c FROM public.events', false, true, '')))[1]::text
  WHERE to_regclass('public.events') IS NOT NULL;
"""
# No writer while it counts and names the moment, so both are the same state. NOWAIT: it never waits for a writer, so it can block none
# in a circle; `moment` tries again. The transaction id makes COMMIT write the log out at once, and the closed segment
# makes Barman confirm it at once: on a quiet server nothing else would.
MOMENT = f"""BEGIN;
DO $$ DECLARE t text; BEGIN
  SELECT string_agg(format('%I.%I', n.nspname, c.relname), ', ') INTO t {TABLES};
  IF t IS NOT NULL THEN EXECUTE 'LOCK TABLE ' || t || ' IN SHARE MODE NOWAIT'; END IF; END $$;
{COUNTS}SELECT 'lsn|' || pg_create_restore_point('NAME') FROM pg_current_xact_id();
COMMIT;
SELECT 'switched|' || pg_switch_wal();
"""


def _facts(text):
    return dict(ln.rsplit("|", 1) for ln in text.splitlines() if "|" in ln)


def moment(stack, db, name):
    """Name a moment of the live server's log. -> what the database held then: {table: rows, "newest event": id}. Returns once Barman
    has confirmed that moment on its disk and filed it."""
    end = time.monotonic() + store_backup.STREAM_S
    while True:
        try:
            got = _facts(store_backup.sql(stack, MOMENT.replace("NAME", name), db, "counting the live rows", 600))
            break
        except store.StoreError as e:           # a writer was at work: it is never kept waiting
            if "could not obtain lock" not in str(e) or time.monotonic() > end:
                raise
            time.sleep(0.2)
    lsn, end = got.pop("lsn"), time.monotonic() + store_backup.STREAM_S
    ask = ("SELECT count(*) FROM pg_stat_replication r JOIN pg_replication_slots s ON s.active_pid = r.pid WHERE s.slot_name = 'barman' "
           f"AND r.flush_lsn >= '{lsn}'::pg_lsn")
    while store_backup.sql(stack, ask).strip() != "1":
        if time.monotonic() > end:
            raise store.StoreError(f"Barman did not fetch the newest entry of the server's log within {store_backup.STREAM_S} s")
        time.sleep(0.5)
    store_backup.barman(stack, "archive-wal", "store")
    got.pop("switched")
    return got


# Under Barman's own lock, so never a list that is being rewritten. One that is missing Barman makes anew from the files, as it does itself.
LIST = """L=/backup/store/wals/store-xlog.db
[ -e $L ] || barman rebuild-xlogdb store >&2
exec flock -s /run/barman/.store-xlogdb.lock cat $L"""


def _listed(stack, to):
    """Barman's list of the log names each piece since the newest base backup, as it is on the disk. The restore does not read the list
    (`--get-wal`), but Barman's own clearing up and a plain restore do."""
    newest = [b["id"] for b in store_older.catalogue(to)][-1:]
    info = cli_store._read(os.path.join(to, "store", "meta", f"{''.join(newest)}-backup.info")) or ""
    begin, wals = re.search(r"^begin_wal=([0-9A-F]{24})$", info, re.M), os.path.join(to, "store", "wals")
    if not begin:
        raise store.StoreError("the newest base backup does not say where its log begins")
    # The files first: what is filed after this look may be in the list, and what is seen here must be. Older ones may be deleted meanwhile.
    there = {os.path.basename(p) for p in glob.glob(os.path.join(glob.escape(wals), "*", "*"))}
    if not os.path.exists(os.path.join(wals, "store-xlog.db")):
        print("Barman's list of the log was missing: made anew from the files")
    text = cli_store._run(cli_store._compose(stack, "--profile", "backup", "exec", "-T", "barman", "sh", "-c", LIST), "reading Barman's list of the log")
    lines = [ln.split("\t") for ln in text.splitlines()]
    sizes, bad = {f[0]: f[1] for f in lines if len(f) == 5}, sum(len(f) != 5 for f in lines)
    for n in {*there, *sizes}:
        if re.fullmatch("[0-9A-F]{24}", n) and n >= begin.group(1):
            try:
                bad += sizes.get(n) != str(os.path.getsize(os.path.join(wals, n[:16], n)))
            except FileNotFoundError:
                bad += 1
    if bad:
        raise store.StoreError(f"Barman's list of the log is damaged, {bad} entries are not as the files: docker compose --profile backup exec "
                               f"barman barman rebuild-xlogdb store, in {stack}")


def _clear(name, tmp):
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):       # `docker run` with this name says more
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, timeout=60)
    shutil.rmtree(tmp, ignore_errors=True)
    if os.path.lexists(tmp):
        raise store.StoreError(f"the drill's folder {tmp} cannot be removed")


def _restore(stack, to, db, name):
    """Restore the copy up to the moment `name` in a container without the live server's socket or data. -> its `_facts`."""
    box, tmp = cli_store.project(stack).replace("store-", "store-drill-"), to + "-drill"
    _clear(box, tmp)                            # a killed drill's
    try:
        os.mkdir(tmp, 0o700)
        p = subprocess.run(["docker", "run", "--rm", "--pull", "never", "-i", "--init", "--name", box, "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
                            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--read-only", "--shm-size", "256m", "--tmpfs",
                            f"/run/barman:mode=0700,uid={os.getuid()},gid={os.getgid()}", "--tmpfs", "/tmp", "-v", f"{to}:/backup:ro", "-v",
                            f"{tmp}:/drill", f"ccbridge-barman:{store_backup.tag()}", "sh", "/usr/local/bin/drill.sh", name, db],
                           input=COUNTS, capture_output=True, text=True, errors="replace", timeout=store_backup.LONG_S)
    except subprocess.TimeoutExpired:
        raise store.StoreError(f"no end after {store_backup.LONG_S} s") from None
    except OSError as e:
        raise store.StoreError(str(e)) from None
    finally:
        _clear(box, tmp)
    if p.returncode:
        steps = re.findall(r"^drill: (.*)$", p.stderr, re.M)
        raise store.StoreError(f"{steps[-1] if steps else 'starting its container'} failed: {cli_store._last(p.stderr)}")
    return _facts(p.stdout)


@contextlib.contextmanager
def _ended_cleanly():
    """`systemctl stop` or a shutdown (SIGTERM) runs the `finally` blocks too."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def end(*_):
        raise SystemExit(143)
    old = signal.signal(signal.SIGTERM, end)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, old)


def cmd_drill(args):
    """Prove that the copy can be read back. The result is an event for Ve, and `doctor`'s."""
    at, t0 = store.place(), time.monotonic()
    if not store_backup.settings():
        raise store.StoreError(f"there is no backup yet: {store_backup.AGAIN}")
    to, name = store_backup.folder_of(), f"drill_{secrets.token_hex(6)}"
    with store_backup.alone(), _ended_cleanly():
        try:
            store_backup.follow(at["stack"], to)         # after an update of ccbridge its image is another one
            live = moment(at["stack"], at["db"], name)
            back = _restore(at["stack"], to, at["db"], name)
            bad = [f"{k}: {live.get(k, 'none')} live, {back.get(k, 'none')} restored" for k in sorted({*live, *back}) if live.get(k) != back.get(k)]
            if bad or not live:
                raise store.StoreError("the restored copy differs: " + ("; ".join(bad[:5]) or "it holds no table at all"))
            _listed(at["stack"], to)
        except (store.StoreError, OSError) as e:
            store_backup.say("needs-ve", "The restore drill of the task database failed: its backup could not be read back as it should. What "
                                         "to look at: ccbridge store check")
            store_backup.save(drill={"at": time.time(), "ok": False, "text": str(e)})
            bad = store.StoreError(f"the restore drill failed: {e}")
            bad.told = True                     # `by_timer` writes the event of what fails before this block
            raise bad
        rows = sum(int(v) for k, v in live.items() if k != "newest event")
        text = f"{len([k for k in live if k != 'newest event'])} tables, {rows} rows and the newest event as on the live server"
        store_backup.save(drill={"at": time.time(), "ok": True, "text": text})
    store_backup.say("milestone", f"The backup of the task database was restored into a temporary folder and checked: all {rows} rows are there.")
    print(f"restore drill: {text}, in {time.monotonic() - t0:.0f} s; its folder is removed")
    return 0
