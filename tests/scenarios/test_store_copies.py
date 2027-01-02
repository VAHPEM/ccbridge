# -*- coding: utf-8 -*-
"""Store: when a backup is a full one, and what its check says (docs/core/spec/store.md, "Backup"). Barman itself is a stand-in in `docker`: it
takes no copy, it writes down that it took one, as Barman does in its `*-backup.info`."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

DISK, KEPT = world.TOP + "/disk", world.TOP + "/kept"
META = "/barman/store/meta"
DAY = 86400
# The server's answers: Barman's place in its log is there and followed; the log is of the first history.
DOCKER = f"""case "$*" in
  *"barman -f json check"*) echo '{{"store": {{"postgresql": {{"status": "OK", "hint": ""}}}}}}' ;;
  *"barman barman backup"*) [ -e {world.TOP}/no-copy ] && {{ echo "ERROR: no" >&2; exit 1; }}; exec python3 {world.TOP}/copy.py "$@" ;;
  *psql*) q=$(cat); case "$q" in *pg_replication_slots*) echo 't|t|f|1000|21474836480' ;; *pg_walfile_name*) echo 'timeline 00000001' ;; esac ;;
esac; exit 0"""
COPY = f"""import datetime, os, sys
d = "{DISK}{META}"
os.makedirs(d, exist_ok=True)
n = len(os.listdir(d)) + 1
with open(f"{{d}}/20260101T{{n:06}}-backup.info", "w") as f:
    f.write(f"status=DONE\\ntimeline=1\\nbegin_wal={{5:024X}}\\nend_time={{datetime.datetime.now(datetime.timezone.utc)}}\\n"
            f"parent_backup_id={{'x' if '--incremental' in sys.argv else None}}\\n")
"""
# Time goes by: each copy ended so many seconds earlier.
LATER = f"""import datetime, glob, re, sys
for p in glob.glob("{DISK}{META}/*.info"):
    text = open(p).read()
    at = datetime.datetime.fromisoformat(re.search("end_time=(.*)", text)[1]) - datetime.timedelta(seconds=int(sys.argv[1]))
    open(p, "w").write(re.sub("end_time=.*", f"end_time={{at}}", text))
"""
AGES = f"""import datetime, glob, re
now = datetime.datetime.now(datetime.timezone.utc)
for p in sorted(glob.glob("{DISK}{META}/*.info")):
    text = open(p).read()
    print("full" if "parent_backup_id=None" in text else "part", (now - datetime.datetime.fromisoformat(re.search("end_time=(.*)", text)[1])).total_seconds())
"""


def room():
    w = world.World(config={"queue_round": "off"})
    storekit.docker(w, DOCKER)
    for name, text in (("copy", COPY), ("later", LATER), ("ages", AGES)):
        w.write(f"{world.TOP}/{name}.py", text)
    w.sh(f"mkdir -m 700 {DISK}; cp {w.tree}/deploy/postgres/compose.yaml {world.PG}/; umask 077; echo secret > {world.STATE}/store/barman.pass")
    return w


def later(w, seconds):
    w.sh(f"python3 {world.TOP}/later.py {seconds}")


def copies(w):
    """[(full or part, its age in s)], oldest first"""
    return [(kind, float(age)) for kind, age in (ln.split() for ln in w.sh(f"python3 {world.TOP}/ages.py").splitlines())]


def check(w, size):
    """`store check` while the backup's disk has this size, with the copies that were made -> the answer"""
    w.sh(f"rm -rf {KEPT}; cp -a {DISK} {KEPT}")
    disk = ["unshare", "--user", "--map-current-user", "--keep-caps", "--mount", "sh", "-c",
            f'mount -t tmpfs -o size={size},mode=700 none {DISK} && cp -a {KEPT}/. {DISK}/ && exec "$@"', "sh"]
    return w.cc("store", "check", before=disk, code=None)


def lines(said, level):
    return [ln for ln in said.out.splitlines() if ln.startswith(level)]


@checks("STORE-41")
def test_two_weeks_of_nights_have_a_full_copy_each_7_days_also_when_the_night_of_the_full_one_was_missed():
    with room() as w:
        for night in range(16):
            if night:
                later(w, DAY)
            if night == 7:                      # the machine is off in the night in which the full copy was due
                continue
            had = len(copies(w))
            w.cc("store", "backup", "--to", DISK + "/barman")
            have = copies(w)
            assert len(have) == had + 1 and have[-1][1] < DAY / 2, f"night {night}: no copy was made"
            assert min(age for kind, age in have if kind == "full") < 7 * DAY, f"night {night}: the newest full copy is older than 7 days: {have}"
            assert night != 8 or have[-1][0] == "full", f"the night after the gap made no full copy: {have}"


@checks("STORE-44")
def test_a_disk_with_less_than_5_gb_is_a_failure():
    with room() as w:
        w.cc("store", "backup", "--to", DISK + "/barman")
        r = check(w, "4g")
        assert r.code == 1 and any(" GB free" in ln for ln in lines(r, "FAIL")), r.out


@differs("STORE-44", "store", "ends with 1 for a mere warning")
def test_a_late_copy_is_a_warning_and_no_failure():
    with room() as w:
        w.cc("store", "backup", "--to", DISK + "/barman")
        later(w, 27 * 3600)
        r = check(w, "40g")
        if not any("27 h" in ln for ln in lines(r, "WARN")) or lines(r, "FAIL"):
            raise world.WorldError(f"the late copy is not told as a warning, or something else failed: {r.out}{r.err}")
        assert r.code == 0, f"it ends with 1 for a mere warning: {r.out}"


@differs("STORE-44", "store", "no copy at all is only a warning")
def test_no_copy_at_all_is_a_failure():
    with room() as w:
        w.write(world.TOP + "/no-copy", "")
        w.cc("store", "backup", "--to", DISK + "/barman", code=1)
        r = check(w, "40g")
        assert r.code == 1, r.out
        assert any("backup" in ln for ln in lines(r, "FAIL")), f"no copy at all is only a warning: {r.out}"
