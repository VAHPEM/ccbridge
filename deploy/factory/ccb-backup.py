#!/usr/bin/python3 -I
# -*- coding: utf-8 -*-
"""The daily base backup and the monthly restore drill of the factory's store, once the core has an account of its own (docs/design/STORE.md 8.1).

    ccb-backup.py backup [--full]     factory-backup.service, each day; --full by hand only
    ccb-backup.py drill               factory-drill.service, on the 1st of each month

`switch.sh` installs this file as root's and two timers of root that run it: both need Docker, and whoever has Docker is root, so neither the core nor
a person gets it. It imports nothing of ccbridge's and takes no path, name or command from a file: all of them stand below. What others can write (the
copy itself, the rows of the database) is only compared and counted here, and is opened by programs in containers that run as the core's user id.
How each run ended is in STATE, for everybody to read: `ccbridge store check` and `ccbridge doctor` say it, and when the last good one is too old.
The drill is `ccbridge store drill` (ccbridge/store_drill.py) without ccbridge; `tests/test_factory_backup.py` holds the shared words against it."""
import contextlib
import datetime
import fcntl
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

STACK = "/srv/stacks/postgres"                      # as in switch.sh
BACKUP = "/backup/postgres"                         # root's own folder; Barman's is barman/ in it
STATE = "/var/lib/ccb-backup"
DB = "factory"
LONG_S, STREAM_S, START_S = 2 * 3600, 60, 180       # a copy or a drill; the log's way to Barman; the containers after a boot
FULL_DAYS = 7
SLOT = """SELECT s.slot_name IS NOT NULL, coalesce(s.active, false), coalesce(s.wal_status = 'lost' OR s.invalidation_reason IS NOT NULL, false)
  FROM (SELECT 1) one LEFT JOIN pg_replication_slots s ON s.slot_name = 'barman'"""
TABLES = """FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind = 'r' AND c.relpersistence = 'p'
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')"""
COUNTS = f"""SELECT format('%I.%I', n.nspname, c.relname) || '|' ||
  (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text {TABLES} ORDER BY 1;
SELECT 'newest event|' || (xpath('/row/c/text()', query_to_xml('SELECT coalesce(max(id), 0) AS c FROM public.events', false, true, '')))[1]::text
  WHERE to_regclass('public.events') IS NOT NULL;
"""
# No writer while it counts and names the moment, so both are the same state; NOWAIT: it keeps nobody waiting (ccbridge/store_drill.py)
MOMENT = f"""BEGIN;
DO $$ DECLARE t text; BEGIN
  SELECT string_agg(format('%I.%I', n.nspname, c.relname), ', ') INTO t {TABLES};
  IF t IS NOT NULL THEN EXECUTE 'LOCK TABLE ' || t || ' IN SHARE MODE NOWAIT'; END IF; END $$;
{COUNTS}SELECT 'lsn|' || pg_create_restore_point('NAME') FROM pg_current_xact_id();
COMMIT;
SELECT 'switched|' || pg_switch_wal();
"""
INFOS = 'for f in /backup/store/meta/*-backup.info; do [ ! -e "$f" ] || { echo "== ${f##*/}"; cat "$f"; echo; }; done'
FILED = "find /backup/store/wals -mindepth 2 -type f -printf '%f\\t%s\\n'"
# Under Barman's own lock, so never a list that is being rewritten; the files before and after it, because the log goes on arriving
LISTED = f"""set -e; L=/backup/store/wals/store-xlog.db
[ -e $L ] || barman rebuild-xlogdb store >&2
{FILED}; echo ==; flock -s /run/barman/.store-xlogdb.lock cat $L; echo ==; {FILED}"""


class Bad(Exception):
    """What went wrong, in one sentence."""


def last(text, none="no output"):
    return (text.strip().splitlines() or [none])[-1][:300]


def run(argv, what, timeout=120, **kw):
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, errors="replace", timeout=timeout,
                           **({} if "input" in kw else {"stdin": subprocess.DEVNULL}), **kw)
    except FileNotFoundError:
        raise Bad(f"{what}: {argv[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise Bad(f"{what}: no end after {timeout} s") from None
    if p.returncode:
        steps = re.findall(r"^drill: (.*)$", p.stderr, re.M)
        raise Bad(f"{steps[-1] if steps else what} failed: {last(p.stderr or p.stdout)}")
    return p.stdout


# --- the two containers ----------------------------------------------------------------------------------------------------
def project():
    return "ccbridge-store-" + hashlib.sha256(STACK.encode()).hexdigest()[:12]


def container(service):
    """Its id, by the labels that `docker compose` gave it; right after a boot it may still be starting."""
    end = time.monotonic() + START_S
    while True:
        try:
            ids = run(["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project()}", "--filter",
                       f"label=com.docker.compose.service={service}"], "docker ps").split()
        except Bad:
            if time.monotonic() > end:
                raise
            ids = []
        if len(ids) == 1:
            return ids[0]
        if time.monotonic() > end:
            raise Bad(f"the container {service} does not run")
        time.sleep(2)


def inside(service, *argv, what, timeout=120):
    """A program in a container; `timeout` ends it there too: Docker's own client leaves it running."""
    return run(["docker", "exec", container(service), "timeout", "-k", "10", str(timeout), *argv], what, timeout + 30)


def barman(*args, what=None, timeout=120):
    return inside("barman", "barman", *args, what=what or f"barman {args[0]}", timeout=timeout)


def sql(text, db="postgres", what="asking the server", timeout=60):
    return run(["docker", "exec", "-i", "-u", "postgres", container("postgres"), "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-h", "/run/superuser", db],
               what, timeout, input=text)


def catalogue():
    """The finished base backups, oldest first: [{"id", "end", "full", "begin"}]."""
    out = []
    for part in ("\n" + inside("barman", "sh", "-c", INFOS, what="reading the list of base backups")).split("\n== ")[1:]:
        name, _, text = part.partition("\n")
        d = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)
        if not d.get("status"):
            raise Bad(f"{name} is damaged: is the backup disk failing?")
        if d["status"] == "DONE":
            try:
                end = datetime.datetime.fromisoformat(d.get("end_time", "")).timestamp()
            except ValueError:
                raise Bad(f"{name} is damaged: it does not say when it ended") from None
            out.append({"id": name[:-len("-backup.info")], "end": end, "full": d.get("parent_backup_id", "None") == "None", "begin": d.get("begin_wal", "")})
    return sorted(out, key=lambda b: b["id"])


def follows():
    """Barman fetches the server's log. A lost place is not made anew here: that is a decision (a gap; is it an older server?), and STORE.md 8.1 has it."""
    end = time.monotonic() + max(STREAM_S, START_S)
    while True:
        try:
            f = sql(SLOT).strip().split("|")
        except Bad:                                     # the server may still be starting
            if time.monotonic() > end:
                raise
            f = []
        if f == ["t", "t", "f"]:
            return
        if len(f) == 3 and (f[2] == "t" or f[0] == "f"):
            raise Bad("Barman's place in the server's log is lost, new changes are not copied (docs/design/STORE.md 8.1)")
        if time.monotonic() > end:
            raise Bad("Barman does not follow the server's log")
        with contextlib.suppress(Bad):
            barman("cron", timeout=60)
        time.sleep(1)


# --- the copy ----------------------------------------------------------------------------------------------------------------
def backup(full=False):
    follows()
    old = catalogue()
    fulls, today = [b["end"] for b in old if b["full"]], datetime.date.today()
    if not fulls:                                       # barman refuses a base backup before it has filed a first piece of the log
        barman("switch-wal", "--force", "--archive", "--archive-timeout", str(STREAM_S), "store", what="fetching the log")
    full = full or not fulls or time.time() - fulls[-1] > FULL_DAYS * 86400 or today.weekday() == 6 and datetime.date.fromtimestamp(fulls[-1]) != today
    barman("backup", *(() if full else ("--incremental", "last-full")), "--wait", "store", what="the base backup", timeout=LONG_S)
    had = {b["id"] for b in old}
    new = [b for b in catalogue() if b["id"] not in had]
    if not new:
        raise Bad("Barman ended without an error, but there is no new base backup")
    return f"{new[-1]['id']}, {'full' if new[-1]['full'] else 'incremental'}"


# --- the drill ---------------------------------------------------------------------------------------------------------------
def facts(text):
    return dict(ln.rsplit("|", 1) for ln in text.splitlines() if "|" in ln)


def moment(name):
    """Name a moment of the live server's log. -> what the database held then; returns once Barman has it on its disk."""
    end = time.monotonic() + STREAM_S
    while True:
        try:
            got = facts(sql(MOMENT.replace("NAME", name), DB, "counting the live rows", 600))
            break
        except Bad as e:                                # a writer was at work
            if "could not obtain lock" not in str(e) or time.monotonic() > end:
                raise
            time.sleep(0.2)
    lsn, end = got.pop("lsn", ""), time.monotonic() + STREAM_S
    got.pop("switched", None)
    if not re.fullmatch(r"[0-9A-F]+/[0-9A-F]+", lsn):
        raise Bad("the server did not name the moment")
    ask = ("SELECT count(*) FROM pg_stat_replication r JOIN pg_replication_slots s ON s.active_pid = r.pid WHERE s.slot_name = 'barman' "
           f"AND r.flush_lsn >= '{lsn}'::pg_lsn")
    while sql(ask).strip() != "1":
        if time.monotonic() > end:
            raise Bad(f"Barman did not fetch the newest entry of the server's log within {STREAM_S} s")
        time.sleep(0.5)
    barman("archive-wal", "store")
    return got


def leftovers(uid):
    """Folders of drills that were killed: ours alone. In BACKUP another account may have a folder of that name."""
    for p in glob.glob(os.path.join(BACKUP, "barman-drill-*")):
        st = os.lstat(p)
        if stat.S_ISDIR(st.st_mode) and st.st_uid in (os.geteuid(), uid):
            shutil.rmtree(p, ignore_errors=True)        # goes through no link


def restore(name):
    """The copy up to the moment `name`, in a container that has it read-only, no network, no socket and no data of the live server. -> its `facts`."""
    try:
        d = json.loads(run(["docker", "inspect", container("barman")], "looking at Barman's container"))[0]
        image, user = d["Image"], d["Config"]["User"]
    except (ValueError, LookupError, TypeError):
        raise Bad("Docker's word about Barman's container was not understood") from None
    if not re.fullmatch(r"[1-9]\d*:[1-9]\d*", user):
        raise Bad("Barman's container does not run as the core's user id")
    uid, gid = map(int, user.split(":"))
    own, box = os.path.join(BACKUP, "barman"), project().replace("store-", "store-drill-")
    if os.path.islink(BACKUP) or os.path.islink(own) or not os.path.isdir(own):
        raise Bad(f"{own} is not there as a plain folder: is the backup disk mounted?")
    clear = ["docker", "rm", "-f", "-v", box]
    subprocess.run(clear, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=60)
    leftovers(uid)
    tmp = tempfile.mkdtemp(prefix="barman-drill-", dir=BACKUP)
    try:
        fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchown(fd, uid, gid)
        finally:
            os.close(fd)
        return facts(run(["docker", "run", "--rm", "--pull", "never", "-i", "--init", "--name", box, "--network", "none", "--user", user, "--cap-drop", "ALL",
                          "--security-opt", "no-new-privileges:true", "--read-only", "--shm-size", "256m", "--tmpfs", f"/run/barman:mode=0700,uid={uid},gid={gid}",
                          "--tmpfs", "/tmp", "--mount", f"type=bind,source={own},target=/backup,readonly", "--mount", f"type=bind,source={tmp},target=/drill",
                          image, "sh", "/usr/local/bin/drill.sh", name, DB], "starting its container", LONG_S, input=COUNTS))
    finally:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(clear, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=60)
        shutil.rmtree(tmp, ignore_errors=True)


def listed():
    """Barman's list of the log names each piece since the newest base backup, with its size. The restore does not read it; Barman's clearing up does."""
    begin = (catalogue() or [{"begin": ""}])[-1]["begin"]
    if not re.fullmatch("[0-9A-F]{24}", begin):
        raise Bad("the newest base backup does not say where its log begins")
    parts = inside("barman", "sh", "-c", LISTED, what="reading Barman's list of the log", timeout=600).split("==\n")
    if len(parts) != 3:
        raise Bad("Barman's list of the log was not understood")
    was, now = (dict(ln.split("\t") for ln in p.splitlines() if ln.count("\t") == 1) for p in (parts[0], parts[2]))
    lines = [ln.split("\t") for ln in parts[1].splitlines()]
    sizes = {f[0]: f[1] for f in lines if len(f) == 5}
    bad = sum(len(f) != 5 for f in lines) + sum(1 for n in {*was, *sizes} if re.fullmatch("[0-9A-F]{24}", n) and n >= begin and (n not in now or sizes.get(n) != now[n]))
    if bad:
        raise Bad(f"Barman's list of the log is damaged, {bad} entries are not as the files")


def drill():
    follows()
    name = f"drill_{secrets.token_hex(6)}"
    live = moment(name)
    back = restore(name)
    bad = [f"{k}: {live.get(k, 'none')} live, {back.get(k, 'none')} restored" for k in sorted({*live, *back}) if live.get(k) != back.get(k)]
    if bad or not live:
        raise Bad("the restored copy differs: " + ("; ".join(bad[:5]) or "it holds no table at all"))
    listed()
    tables = [k for k in live if k != "newest event"]
    return f"{len(tables)} tables, {sum(int(live[k]) for k in tables)} rows and the newest event as on the live server"


# --- how it ended --------------------------------------------------------------------------------------------------------------
def note(what, ok, text):
    path = os.path.join(STATE, "state.json")
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    was = d.get(what) if isinstance(d.get(what), dict) else {}
    now = time.time()
    d[what] = {"at": now, "ok": ok, "text": " ".join(text.split())[:600], "good": now if ok else was.get("good")}
    if what == "backup":
        with contextlib.suppress(OSError):
            d[what]["free"] = shutil.disk_usage(os.path.join(BACKUP, "barman")).free
    with open(path + ".new", "w", encoding="utf-8") as fh:
        json.dump(d, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(path + ".new", 0o644)
    os.replace(path + ".new", path)


def ended(*_):
    raise SystemExit(143)                               # `systemctl stop`, a shutdown: the drill's `finally` removes its container and folder


def main(argv):
    work = {("backup",): backup, ("backup", "--full"): lambda: backup(True), ("drill",): drill}.get(tuple(argv))
    if not work:
        print("ccb-backup.py backup [--full] | drill", file=sys.stderr)
        return 2
    if os.geteuid():
        print("ccb-backup.py: root only", file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, ended)
    os.makedirs(STATE, mode=0o755, exist_ok=True)
    with open(os.path.join(STATE, "lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)                # one at a time
        try:
            text = work()
        except SystemExit:
            note(argv[0], False, "it was stopped before its end")
            raise
        except Exception as e:  # noqa: BLE001 - a defect of ours too: who looks at `store check` must see it
            text = str(e) if isinstance(e, Bad) else f"{type(e).__name__}: {e}"
            note(argv[0], False, text)
            print(f"ccb-backup.py: {argv[0]} failed: {text}", file=sys.stderr)
            return 1
        note(argv[0], True, text)
    print(f"{argv[0]}: {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
