# -*- coding: utf-8 -*-
"""A real backup before, during and after the core has its own account: the same catalogue goes on, and what lies beside it stays the first person's.
Every fact is one word in the result, `backup`; a false one, or one that could not be looked at, makes the run red."""
import hashlib
import os
import subprocess
from pathlib import Path

from common import PEOPLE, SRV, Fault, ccb, result, run, say, wait

BACKUP = Path("/backup/postgres")
OWN = BACKUP / "barman"
BESIDE = [BACKUP / "products/made.txt", BACKUP / "watch/seen.txt"]
HIS = PEOPLE["ve"]
SERVICE = "com.docker.compose.service=barman"
CATALOGUE = ("cd /srv/factory/app/ccbridge && exec python3 -c 'from ccbridge import store_backup as b, store_older as o\n"
             "for c in o.catalogue(b.folder_of()): print(c[\"id\"])'")
first = {}                                                  # what was there before the switch


def barman(*args, limit=180):
    ids = run(["docker", "ps", "-q", "--filter", f"label={SERVICE}"], check=True).stdout.split()
    if len(ids) != 1:
        raise Fault(f"{len(ids)} containers of Barman run")
    return run(["docker", "exec", ids[0], "barman", *args], limit=limit)


def listed():
    return set(barman("list-backups", "--minimal", "store").stdout.split())


def pieces():
    """The whole pieces of the server's log in the folder."""
    return {n for _, _, names in os.walk(OWN / "store/wals") for n in names if len(n.split(".")[0]) == 24}


def log_arrives():
    """A piece that was not there comes: the server is told to begin a new one, until Barman's receiver has connected."""
    had = pieces()
    wait("a new piece of the log", lambda: barman("switch-wal", "--force", "--archive", "--archive-timeout", "30", "store", limit=90) and pieces() - had, 240, 2)
    return True


def new_backup(take):
    had = listed()
    return take().returncode == 0 and len(listed() - had) == 1 and had <= listed()


def beside():
    """Owner, mode and content of all that lies beside Barman's folder."""
    out = {}
    for top, dirs, files in os.walk(BACKUP):
        if Path(top) == BACKUP:
            dirs.remove("barman")
        for n in dirs + files:
            p, st = Path(top) / n, os.lstat(os.path.join(top, n))
            out[str(p)] = [st.st_uid, st.st_gid, st.st_mode, hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""]
    return out


def above():
    st = os.stat(BACKUP)
    return [st.st_uid, st.st_gid, st.st_mode]


def he_writes():
    """The first person's programs go on filling the folders beside it."""
    good = [run(["sh", "-c", 'echo more >"$1.new" && cat "$1" "$1.new" && rm "$1.new"', "sh", p], HIS).returncode == 0 for p in BESIDE]
    return all(good) and beside() == first["beside"]


def in_the_core(text, *args):
    """As the core's account, with what its unit lets it see."""
    pid = run(["systemctl", "show", "-p", "MainPID", "--value", "factory.service"], check=True).stdout.strip()
    st = os.stat(SRV)
    return run(["nsenter", "-t", pid, "-m", "-S", str(st.st_uid), "-G", str(st.st_gid), "--", "env", "-i", f"HOME={SRV}", f"CCBRIDGE_HOME={SRV}", "PATH=/usr/bin:/bin",
                "LC_ALL=C.UTF-8", "sh", "-c", text, "sh", *args])


def core_reaches_its_own():
    got = in_the_core(CATALOGUE)
    return got.returncode == 0 and set(got.stdout.split()) == listed() and in_the_core('echo x >"$1/.try" && rm "$1/.try"', OWN).returncode == 0


def core_reads_nothing_beside():
    """Neither with the unit's view nor as the plain account; each file is there and its owner reads it (`he_writes`)."""
    seen = in_the_core('ls -A "$1"', BACKUP)
    plain = run(["ls", "-A", BACKUP], "factory")
    return (seen.stdout.split() == ["barman"] and plain.returncode != 0 and not plain.stdout
            and all(p.exists() and in_the_core('cat "$1"', p).returncode and run(["cat", p], "factory").returncode for p in BESIDE))


def he_cannot_take_it():
    """The first person neither reads the core's copy nor puts another folder in its place."""
    ino = os.stat(OWN).st_ino
    got = [run(["ls", "-A", OWN], HIS).returncode, run(["mv", "-T", OWN, BACKUP / "away"], HIS).returncode, run(["rmdir", OWN], HIS).returncode]
    return all(got) and os.stat(OWN).st_ino == ino


def core_dumps():
    return run(["systemctl", "start", "factory-dump.service"], limit=300).returncode == 0 and bool(list(Path("/srv/stacks/postgres/dump").glob("factory-*.dump")))


def dumps():
    return {p.name: p.stat().st_mtime_ns for p in Path("/srv/stacks/postgres/dump").glob("factory-*.dump")}


def dumps_anew():
    had = dumps()
    return run(["systemctl", "start", "factory-dump.service"], limit=300).returncode == 0 and dumps() != had


def core_restarts():
    """The core is started anew, stays up and answers the first person."""
    run(["systemctl", "restart", "factory.service"], limit=180, check=True)
    wait("the core's answer", lambda: ccb("ve", "task", "list").returncode == 0, 90, 2)
    return run(["systemctl", "is-active", "factory.service"]).stdout.strip() == "active"


def whole():
    """Owner, mode and content of the backup's place, but for what goes on arriving in Barman's own folder."""
    st = os.stat(OWN)
    return [above(), beside(), st.st_ino, st.st_uid, st.st_gid, st.st_mode]


def owned_by(account):
    st = os.stat(OWN)
    return run(["id", "-u", account], check=True).stdout.strip() == str(st.st_uid) and st.st_mode & 0o7777 == 0o700


def judge(when, **facts):
    """Each fact is looked at, whatever the one before it said."""
    out = {}
    for name, fn in facts.items():
        try:
            out[name] = fn() is True
        except (Fault, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            out[name] = False
            say(f"FAULT backup, {name}: {type(e).__name__}: {e}")
        say(f"{'right' if out[name] else 'WRONG'}: the backup {when.replace('_', ' ')}: {name.replace('_', ' ')}")
    d = {**result().get("backup", {}), when: out}
    d["ok"] = set(d) >= {"before", "after_switch", "after_back", "switched_again", "folder_away", "folder_again"} and all(all(v.values()) for k, v in d.items() if k != "ok")
    result(backup=d)


# --- called by setup.py --------------------------------------------------------------------------------------------------------
def before():
    """In one account, as it is today: `ccbridge store backup`, and folders of other parts beside it."""
    run(["install", "-d", "-m", "0755", BACKUP.parent], check=True)
    run(["install", "-d", "-o", HIS, "-g", HIS, "-m", "0700", BACKUP], check=True)
    for p in BESIDE:
        run(["sh", "-c", 'mkdir -m 0755 "$(dirname "$1")" && echo "of another part" >"$1" && chmod 0644 "$1"', "sh", p], HIS, check=True)
    ccb("ve", "store", "backup", limit=1200, check=True)
    first.update(ids=listed(), beside=beside(), above=above())
    judge("before", one_is_listed=lambda: len(first["ids"]) == 1, log_arrives=log_arrives, first_person_owns_it=lambda: owned_by(HIS))


def _switched(**more):
    return dict(same_backups_listed=lambda: first["ids"] <= listed(), log_arrives=log_arrives, new_base_backup=lambda: new_backup(lambda: barman("backup", "--wait", "store", limit=600)),
                siblings_unchanged=lambda: beside() == first["beside"], first_person_writes_in_siblings=he_writes, core_owns_it=lambda: owned_by("factory"),
                core_reaches_its_folder=core_reaches_its_own, core_cannot_read_siblings=core_reads_nothing_beside, first_person_cannot_take_it=he_cannot_take_it, **more)


def after_switch():
    judge("after_switch", **_switched())
    first["ids"] = listed() | first["ids"]


def after_back():
    """The first person is in the group `docker` again and their state is no longer frozen."""
    judge("after_back", same_backups_listed=lambda: first["ids"] <= listed(), log_arrives=log_arrives,
          first_person_takes_a_base_backup=lambda: new_backup(lambda: ccb("ve", "store", "backup", limit=1200)), siblings_unchanged=lambda: beside() == first["beside"],
          first_person_writes_in_siblings=he_writes, first_person_owns_it=lambda: owned_by(HIS), folder_above_as_before=lambda: above() == first["above"])
    first["ids"] = listed() | first["ids"]


def switched_again():
    judge("switched_again", **_switched(core_dumps=core_dumps))


def folder_away(switch):
    """The backup's disk is not mounted: its place is empty. The core and its dump need nothing of it, and when it is there again nothing has changed.
    `switch`: runs switch.sh with the same words. Barman holds the folder open meanwhile, wherever it lies."""
    kept, was = BACKUP.with_name("postgres.away"), whole()
    BACKUP.rename(kept)
    try:
        judge("folder_away", core_restarts=core_restarts, core_dumps=dumps_anew, nothing_written_there=lambda: not BACKUP.exists() or not os.listdir(BACKUP))
    finally:
        if BACKUP.exists():
            BACKUP.rmdir()                                  # systemd makes the place for the unit's view; something in it: this fails, and is seen
        kept.rename(BACKUP)
    judge("folder_again", second_run_changes_nothing=lambda: "nothing to do" in switch().stdout, all_as_before=lambda: whole() == was,
          core_restarts=core_restarts, core_reaches_its_folder=core_reaches_its_own, core_cannot_read_siblings=core_reads_nothing_beside, log_arrives=log_arrives)
