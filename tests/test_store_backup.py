# -*- coding: utf-8 -*-
"""`ccbridge store backup | check | drill | dump | timers` without Docker: `docker`, `systemctl` and `loginctl` are stand-ins that note their arguments. What
real containers do: test_store_backup_copy.py, _drill.py and _lost.py."""
import errno
import glob
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import shutil
import time
import types

import pytest

import store_both
import quick_clock
import store_cluster
from ccbridge import autostart_linux, autostart_timers, cli, cli_store, orch_base, proctree, store, store_backup, store_drill, store_older

DOCKER = r"""#!/bin/sh
D=$(dirname "$0"); echo "$*" >> "$D/argv"
case "$*" in
  *"barman barman -f json check"*) [ -f "$D/away" ] && { echo 'service "barman" is not running' >&2; exit 1; }; cat "$D/check" ;;
  *"barman barman backup"*) [ -f "$D/full-disk" ] && { echo "ERROR: No space left on device" >&2; exit 1; }
    [ -f "$D/idle" ] || python3 "$D/base.py" "$*" ;;
  *"barman barman"*) ;;
  *" logs "*) [ -f "$D/nologs" ] && exit 1; python3 "$D/logs.py" "$@" ;;
  *"barman sh -c"*store-xlog.db*) cat "$D/list" ;;
  *pg_dumpall*) echo ROLES ;;
  *pg_dump*) [ -f "$D/nodump" ] && { echo "pg_dump: error: no" >&2; exit 1; }; echo DUMP ;;
  *psql*) q=$(cat); echo "$q" >> "$D/sql"
    case "$q" in *slot_name\ IS\ NOT*) cat "$D/slot" ;; *datallowconn*) echo factory; echo shop ;; *pg_stat_replication*) echo 1 ;;
      *sha256*) cat "$D/piece" ;; *"'timeline '"*) cat "$D/timeline" ;;
      *"SHARE MODE NOWAIT"*) [ -f "$D/writer" ] && { rm "$D/writer"; echo 'ERROR:  could not obtain lock on relation "events"' >&2; exit 3; }
        cat "$D/live"; echo "lsn|0/100"; echo "switched|0/200" ;; esac ;;
  "run --rm"*) for a; do case "$a" in *:/drill) t=${a%%:*}; mkdir "$t/data"; echo x > "$t/data/x" ;; esac; done
    [ -f "$D/slow" ] && { touch "$D/restoring"; exec sleep 60; }
    [ -f "$D/broken" ] && { echo "drill: restoring it" >&2; echo "no such backup" >&2; exit 1; }; cat "$D/back" ;;
esac
"""
BASE = r"""import datetime, os, sys
env = dict(ln.rstrip("\n").split("=", 1) for ln in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "s", ".env")))
d = os.path.join(env["STORE_BACKUP"], "store", "meta")
os.makedirs(d, exist_ok=True)
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ids"), "a+") as fh:           # as with Barman no id comes twice
    fh.write("x")
    n = fh.tell()
with open(os.path.join(d, f"202601{n:02}T000000-backup.info"), "w") as fh:
    fh.write(f"status=DONE\ntimeline={int(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'timeline')).read().split()[1], 16)}\nbegin_wal={5:024X}\nend_time={datetime.datetime.now(datetime.timezone.utc)}\nparent_backup_id={'x' if '--incremental' in sys.argv[1] else None}\n")
"""
LOGS = r"""import os, sys, time
since = sys.argv[sys.argv.index("--since") + 1]
since = time.time() - float(since[:-1]) if since.endswith("s") else float(since)
for ln in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "log")):        # "SECONDS TEXT": said so long after (before: < 0) this file
    after, text = ln.split(" ", 1)
    if os.path.getmtime(os.path.join(os.path.dirname(os.path.abspath(__file__)), "log")) + float(after) >= since:
        print(text, end="")
"""
GOOD = json.dumps({"store": {"postgresql": {"status": "OK", "hint": ""}, "replication_slot": {"status": "OK", "hint": ""}}})
LIVE = "public.events|7\npublic.tasks|3\nnewest event|9\n"


@pytest.fixture
def at(monkeypatch):
    """A home with a stack and the stand-ins. `.d(name, text)` writes a file beside them: what they answer, or that they fail."""
    root = os.path.realpath(tempfile.mkdtemp(prefix="ccb-bk-", dir="/tmp" if os.path.isdir("/tmp") else None))
    fake, home, stack, disk = (os.path.join(root, x) for x in ("fake", "h", "s", "disk"))
    for d in (fake, home, stack, disk, home + "/store", stack + "/run"):
        os.mkdir(d, 0o700)

    def d(name, text="", mode=0o600):
        with open(os.path.join(fake, name), "w") as fh:
            fh.write(text)
        os.chmod(fh.name, mode)
        return fh.name
    d("docker", DOCKER, 0o755), d("base.py", BASE), d("logs.py", LOGS), d("log", "60 ERROR: no room\n60 a later line\n"), d("check", "a log line\n" + GOOD), d("slot", "t|t|f|1000|21474836480\n"), d("live", LIVE), d("back", LIVE)
    d("argv"), d("sql"), d("calls"), d("list"), d("piece"), d("timeline", "timeline 00000001\n")
    monkeypatch.setenv("CCBRIDGE_SYSTEMCTL", d("systemctl", f'#!/bin/sh\necho "$*" >> {fake}/calls\n[ ! -f {fake}/deaf ] || exit 1\n'
                                                            f'case "$*" in *enable*) touch {fake}/on;; *disable*) rm -f {fake}/on;; *show*)\n'
                                                            f'[ -f {fake}/on ] && printf "ActiveState=active\\nUnitFileState=enabled\\n" || echo ActiveState=inactive;; esac\n', 0o755))
    monkeypatch.setenv("CCBRIDGE_LOGINCTL", d("loginctl", "#!/bin/sh\necho Linger=yes\n", 0o755))
    monkeypatch.setenv("PATH", fake + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("CCBRIDGE_HOME", home)
    monkeypatch.setattr(autostart_linux, "unit_path", lambda: __import__("pathlib").Path(root, "units", "x.service"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    monkeypatch.setattr(store_backup, "BACKUP", disk)
    monkeypatch.setattr(store_backup, "RESTIC", d("excludes", "/srv/stacks/postgres/data\n"))
    for name in ("barman", "factory"):
        with open(f"{home}/store/{name}.pass", "w") as fh:
            os.chmod(fh.name, 0o600)
            fh.write("sEcReT" + name)
    with open(home + "/store/server.json", "w") as fh:
        json.dump({"home": home, "stack": stack, "run": stack + "/run", "db": "factory"}, fh)
    shutil.copy(str(cli_store.source("compose.yaml")), stack)
    with quick_clock.on(store_backup):          # the stand-ins answer at once and nothing else runs: no look needs its second
        yield types.SimpleNamespace(d=d, root=root, fake=fake, home=home, stack=stack, disk=disk, to=disk + "/barman",
                                    read=lambda n: open(os.path.join(fake, n)).read())
    shutil.rmtree(root)


def run(capsys, *argv):
    code = cli.main(["store", *argv])
    got = capsys.readouterr()
    return code, got.out + got.err


def said(home):
    return [json.loads(ln) for p in glob.glob(home + "/logs/*/*.jsonl") for ln in open(p)]


def rows(capsys):
    return {ln[5:].partition(": ")[0]: (ln[:4].strip(), ln[5:].partition(": ")[2]) for ln in run(capsys, "check")[1].splitlines()}


def test_store_backup_copy_starts_barman_and_takes_a_full_then_incremental_ones(at, capsys, monkeypatch):
    class Monday(store_backup.datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 1, 5)
    monkeypatch.setattr(store_backup.datetime, "date", Monday)
    code, out = run(capsys, "backup")
    assert code == 0 and ", full, in " + at.to in out, out
    assert stat.S_IMODE(os.stat(at.to).st_mode) == 0o700
    argv = at.read("argv")
    assert "up -d --no-deps barman" in argv and "switch-wal --force --archive" in argv and "TO barman" in at.read("sql")
    assert ", incremental, in " in run(capsys, "backup")[1] and ", full, in " in run(capsys, "backup", "--full")[1]
    monkeypatch.setattr(Monday, "today", classmethod(lambda cls: cls(2026, 1, 4)))         # a Sunday, no full one from that day yet
    assert ", full, in " in run(capsys, "backup")[1]
    assert "sEcReT" not in at.read("argv") + at.read("sql") + out and not said(at.home)
    env = open(at.stack + "/.env").read()
    assert f"STORE_BACKUP={at.to}\nSTORE_BARMAN_PASS={at.home}/store/barman.pass\n" in env and "sEcReT" not in env


def test_store_backup_copy_compose_gives_barman_no_way_to_the_data():
    text = cli_store.source("compose.yaml").read_text()
    server, _, barman = text.partition("\n  barman:\n")
    assert "./data:" in server and "data" not in re.sub(r"#.*", "", barman)
    assert re.findall(r"source: ([^,]+),", barman) == ["./run", '"${STORE_BACKUP:?run ccbridge store setup}"', '"${STORE_BARMAN_PASS:?run ccbridge store setup}"']
    assert barman.count("create_host_path: false") == 3 and "network_mode: none" in barman and "environment" not in barman
    for f in store_backup.FILES:
        assert "PASSWORD" not in store_backup._source(f).upper().replace("--NO-PASSWORD", "") or f != "barman.conf"


@pytest.mark.parametrize("change, says", [
    (lambda at: shutil.rmtree(at.disk), "is not there (is the backup disk mounted?)"),
    (lambda at: open(at.stack + "/compose.yaml", "w").close(), "is from before the backup: ccbridge store setup --dir "),
    (lambda at: os.chmod(at.home + "/store/barman.pass", 0o644), "with mode 0600")])
def test_store_backup_copy_refuses_before_it_starts_anything(at, capsys, change, says):
    change(at)
    code, out = run(capsys, "backup")
    assert code == 1 and says in out and " up -d" not in at.read("argv") and not os.path.exists(at.home + "/store/backup.json"), out


@pytest.mark.parametrize("state", ["t|f|t|99|100", "f|f|f|0|100"])
def test_store_backup_copy_a_lost_place_is_made_anew_with_a_full_copy(at, capsys, monkeypatch, state):
    assert run(capsys, "backup")[0] == 0
    at.d("argv"), at.d("slot", state)
    real = store_backup._up

    def up(*a):
        real(*a)
        at.d("slot", "t|t|f|0|100")
    monkeypatch.setattr(store_backup, "_up", up)
    code, out = run(capsys, "backup")
    argv = at.read("argv")
    assert code == 0 and ", full, in " in out and argv.index("--drop-slot") < argv.index("--reset") < argv.index("barman backup"), out
    assert [x["kind"] for x in said(at.home)] == ["milestone"]


@pytest.fixture
def monday(monkeypatch):
    class Monday(store_backup.datetime.date):            # on a Sunday each backup is a full one
        @classmethod
        def today(cls):
            return cls(2026, 1, 5)
    monkeypatch.setattr(store_backup.datetime, "date", Monday)
    monkeypatch.setattr(store_backup, "STREAM_S", 1)


def test_store_backup_copy_keeps_an_intact_place_that_nobody_follows(at, capsys, monday):
    """Barman cannot follow (a full disk, say), its place is there: what waits in it is kept."""
    assert run(capsys, "backup")[0] == 0
    at.d("argv"), at.d("slot", "t|f|f|67000000|21474836480\n")
    code, out = run(capsys, "backup", "--timer")
    assert code == 1 and "Barman does not follow the server's log (ERROR: no room); the 67 MB that wait are kept" in out, out
    argv = at.read("argv")
    assert "barman cron" in argv and "--drop-slot" not in argv and "--reset" not in argv and "barman backup" not in argv
    assert [x["kind"] for x in said(at.home)] == ["needs-ve"]
    at.d("slot", "t|t|f|0|21474836480\n")
    assert ", incremental, in " in run(capsys, "backup")[1] and len(said(at.home)) == 1         # no gap, no word on one


SAID = "2026-12-26 05:09:53,378 [439] barman.command_wrappers INFO: store: pg_receivewal: error: "
REMOVED = "unexpected termination of replication stream: ERROR:  requested WAL segment 000000010000000000000004 has already been removed"
FULL = "could not write 16777216 bytes to WAL file: No space left on device"


@pytest.mark.parametrize("cause", [
    REMOVED, 'could not send replication command "START_REPLICATION": ERROR:  requested starting point 0/13000000 on timeline 1 is not in this server\'s history'])
def test_store_backup_copy_begins_anew_when_the_old_place_cannot_go_on(at, capsys, monkeypatch, monday, cause):
    """The place is there, but the server can never give what Barman's folder asks for (words of the real server)."""
    assert run(capsys, "backup")[0] == 0
    at.d("argv"), at.d("slot", "t|f|f|285268480|21474836480\n"), at.d("log", f"60 {SAID}{cause}\n")
    real = store_backup.barman

    def barman(stack, *args, **kw):
        if "--reset" in args:
            at.d("slot", "t|t|f|0|21474836480\n")
        return real(stack, *args, **kw)
    monkeypatch.setattr(store_backup, "barman", barman)
    code, out = run(capsys, "backup", "--timer")
    argv = at.read("argv")
    assert code == 0 and ", full, in " in out and argv.index("--drop-slot") < argv.index("--reset") < argv.index("barman backup"), out
    assert [x["kind"] for x in said(at.home)] == ["milestone"]
    assert ", incremental, in " in run(capsys, "backup")[1] and len(said(at.home)) == 1


def test_store_backup_copy_an_old_complaint_does_not_cost_the_place(at, capsys, monday):
    """The copy was begun anew a minute ago; now the disk is full: what the server said before that is no reason to drop the new place."""
    assert run(capsys, "backup")[0] == 0
    at.d("argv"), at.d("slot", "t|f|f|67000000|21474836480\n"), at.d("log", f"-1 {SAID}{REMOVED}\n60 barman ERROR: {FULL}\n")
    code, out = run(capsys, "backup")
    assert code == 1 and "that wait are kept" in out and FULL in out and "--drop-slot" not in at.read("argv"), out


def test_store_backup_copy_an_older_server_needs_another_folder(at, capsys, monday):
    assert run(capsys, "backup")[0] == 0
    ahead = "ERROR:  requested starting point 0/13000000 is ahead of the WAL flush position of this server 0/9000148"
    at.d("argv"), at.d("slot", "t|f|f|67000000|21474836480\n"), at.d("log", f"60 {SAID}{ahead}\n")
    code, out = run(capsys, "backup")
    assert code == 1 and "ccbridge store backup --to DIR" in out and "--drop-slot" not in at.read("argv"), out


AHEAD = "unexpected termination of replication stream: ERROR:  requested starting point 0/C000000 is ahead of the WAL flush position of this server 0/400F770"
NO_TIMELINE = "starting timeline 2 is not present in the server"


def stays_refused(at, capsys):
    """In its folder, by hand, by timer and for the drill, though the server's log now flows; in another folder it begins anew."""
    at.d("log"), at.d("piece"), at.d("slot", "t|t|f|0|21474836480\n"), at.d("argv")
    for argv in (("backup",), ("backup", "--full"), ("backup", "--timer"), ("drill",), ("backup", "--to", at.to)):
        code, out = run(capsys, *argv)
        assert code == 1 and f"{at.to} cannot take its log" in out and "ccbridge store backup --to DIR" in out, (argv, out)
    argv = at.read("argv")
    assert not any(x in argv for x in ("barman backup", "--drop-slot", " up -d", "run --rm")), argv
    level, text = rows(capsys)["Barman"]
    assert level == "FAIL" and text.endswith("ccbridge store backup --to DIR")
    assert ", full, in " in run(capsys, "backup", "--to", at.disk + "/new")[1]
    assert ", incremental, in " in run(capsys, "backup")[1] and rows(capsys)["Barman"][0] == "OK"
    assert run(capsys, "backup", "--to", at.to)[0] == 1
    shutil.rmtree(at.to)                        # cleared away by hand: a new folder
    assert ", full, in " in run(capsys, "backup", "--to", at.to)[1] and run(capsys, "backup")[0] == 0


def test_store_backup_copy_an_older_server_stays_refused_in_its_folder(at, capsys, monday):
    assert run(capsys, "backup")[0] == 0
    at.d("argv"), at.d("slot", "t|f|f|33617776|21474836480\n"), at.d("log", f"60 {SAID}{AHEAD}\n")
    assert run(capsys, "backup", "--timer")[0] == 1
    assert "stop barman" in at.read("argv") and [x["kind"] for x in said(at.home)] == ["needs-ve"]
    stays_refused(at, capsys)


def test_store_backup_copy_a_missing_timeline_needs_another_folder(at, capsys, monday):
    """A restore in earnest was undone: Barman's folder ends in a timeline that this server never had."""
    assert run(capsys, "backup")[0] == 0
    at.d("argv"), at.d("slot", "t|f|f|33617776|21474836480\n"), at.d("log", f"60 {SAID}{NO_TIMELINE}\n")
    code, out = run(capsys, "backup")
    assert code == 1 and "ccbridge store backup --to DIR" in out and "--drop-slot" not in at.read("argv"), out
    stays_refused(at, capsys)


@pytest.mark.parametrize("sign", ["log", "piece", "ahead"])
def test_store_backup_copy_an_older_server_is_seen_after_it_passed_the_folder(at, capsys, monday, sign):
    """No backup ran while the server refused Barman. Its container's log still says so; or, Barman was away, its newest piece differs."""
    assert run(capsys, "backup")[0] == 0
    os.makedirs(at.to + "/store/wals/0000000100000000")
    with open(at.to + "/store/wals/0000000100000000/000000010000000000000004", "wb") as fh:
        fh.write(b"the log")
    at.d("piece", store_older.hashlib.sha256(b"the log").hexdigest() + "\n")
    assert run(capsys, "backup")[0] == 0 and "pg_wal/000000010000000000000004', 0, 7," in at.read("sql")          # the same log
    at.d("log", f"0 {SAID}{AHEAD}\n") if sign == "log" else at.d("piece", {"piece": "0" * 64, "ahead": "ahead"}[sign] + "\n")
    before = open(at.home + "/store/backup.json").read()
    assert rows(capsys)["Barman"][0] == "FAIL" and open(at.home + "/store/backup.json").read() == before          # a look changes nothing
    at.d("argv")
    assert run(capsys, "backup")[0] == 1 and "barman backup" not in at.read("argv")
    stays_refused(at, capsys)


@pytest.mark.parametrize("when", ["before", "during"])
def test_store_backup_copy_a_piece_of_another_history_refuses_the_folder(at, capsys, monkeypatch, monday, when):
    """Nothing waited in `streaming/`: the older server never refused Barman, which got pieces with names it had."""
    assert run(capsys, "backup")[0] == 0
    os.mkdir(at.to + "/store/errors")

    def got():
        open(at.to + "/store/errors/000000010000000000000005.20261226T063929Z.duplicate", "w").close()
    real = store_backup._stream
    got() if when == "before" else monkeypatch.setattr(store_backup, "_stream", lambda *a: (real(*a), got())[0])
    assert "cannot take its log" in run(capsys, "backup", "--timer")[1]
    monkeypatch.setattr(store_backup, "_stream", real)
    stays_refused(at, capsys)


def test_store_backup_copy_a_restored_server_that_is_followed_begins_anew(at, capsys, monday):
    """Barman follows the new timeline without a word; the log between is missing: a full copy, and Ve is told."""
    assert run(capsys, "backup")[0] == 0
    at.d("timeline", "timeline 00000002\n")
    assert ", full, in " in run(capsys, "backup", "--timer")[1] and [x["kind"] for x in said(at.home)] == ["milestone"]
    assert ", incremental, in " in run(capsys, "backup", "--timer")[1] and len(said(at.home)) == 1


def test_store_backup_copy_another_folder_at_once_remembers_the_old_one(at, capsys, monday):
    assert run(capsys, "backup")[0] == 0
    at.d("log", f"0 {SAID}{AHEAD}\n")
    assert run(capsys, "backup", "--to", at.disk + "/new")[0] == 0
    at.d("log")
    assert run(capsys, "backup")[0] == 0 and "cannot take its log" in run(capsys, "backup", "--to", at.to)[1]


def refuse(at, capsys):
    """The folder is ahead of the server; then the server's log has passed it, and nothing more is said."""
    at.d("slot", "t|f|f|33617776|21474836480\n"), at.d("log", f"0 {SAID}{AHEAD}\n")
    assert "cannot take its log" in run(capsys, "backup")[1]
    at.d("log"), at.d("slot", "t|t|f|0|21474836480\n"), at.d("argv")


@pytest.mark.parametrize("copies", [True, False])
@pytest.mark.parametrize("mount", ["the parent's parent", "the parent", "the folder"])
def test_store_backup_copy_a_refused_folder_stays_refused_after_its_disk_was_away(at, capsys, monday, mount, copies):
    assert run(capsys, "backup")[0] == 0
    os.makedirs(at.to + "/store/wals")
    if not copies:                              # the server was older before a first copy ended
        shutil.rmtree(at.to + "/store/meta")
        store_backup.save(made=None)
    refuse(at, capsys)
    what = at.disk if mount == "the parent's parent" else at.to
    os.rename(what, at.root + "/away")
    if mount == "the folder":
        os.mkdir(what)
    if copies or mount != "the folder":         # without a copy nothing tells an empty mount point from a new folder
        for argv in (("drill", "--timer"), ("backup", "--timer")):
            assert run(capsys, *argv)[0] == 1
    else:
        store_older.look(at.stack, at.to)
    if mount == "the folder":
        shutil.rmtree(what)
    os.rename(at.root + "/away", what)
    stays_refused(at, capsys)


def test_store_backup_copy_a_refused_folder_is_known_after_a_copy_on_its_empty_mount_point(at, capsys, monday):
    assert run(capsys, "backup")[0] == 0
    refuse(at, capsys)
    assert run(capsys, "backup", "--to", at.disk + "/other")[0] == 0
    os.rename(at.to, at.root + "/away")
    assert run(capsys, "backup", "--to", at.to)[0] == 0
    shutil.rmtree(at.to), os.rename(at.root + "/away", at.to)
    stays_refused(at, capsys)


def test_store_backup_copy_a_log_that_was_not_read_is_read_the_next_time(at, capsys, monday):
    assert run(capsys, "backup")[0] == 0
    at.d("log", f"0 {SAID}{AHEAD}\n"), at.d("nologs")
    assert run(capsys, "backup")[0] == 0
    os.unlink(at.fake + "/nologs")
    assert "cannot take its log" in run(capsys, "backup")[1]
    stays_refused(at, capsys)


def piece(to):
    os.makedirs(to + "/store/wals/0000000100000000")
    with open(to + "/store/wals/0000000100000000/000000010000000000000004", "wb") as fh:
        fh.write(b"the log")
    return fh.name


def test_store_backup_copy_a_refused_other_folder_leaves_barman_running(at, capsys, monday):
    new = at.disk + "/new"
    assert run(capsys, "backup")[0] == 0 and run(capsys, "backup", "--to", new)[0] == 0
    piece(at.to), at.d("piece", "ahead\n"), at.d("argv")
    assert f"{at.to} cannot take its log" in run(capsys, "backup", "--to", at.to)[1]
    assert "stop barman" not in at.read("argv") and store_backup.folder_of() == new
    at.d("piece")
    assert ", incremental, in " + new in run(capsys, "backup")[1]
    piece(new), at.d("piece", "ahead\n"), at.d("argv")          # the one in use too
    assert run(capsys, "backup", "--to", at.to)[0] == 1 and run(capsys, "backup")[0] == 1 and "stop barman" in at.read("argv")


def test_store_backup_copy_leaves_a_disk_that_cannot_be_read(at, capsys, monkeypatch, monday):
    assert run(capsys, "backup")[0] == 0
    bad, real = {piece(at.to)}, open

    def broken(name, *a, **k):
        if name in bad:
            raise OSError(errno.EIO, os.strerror(errno.EIO), name)
        return real(name, *a, **k)
    monkeypatch.setattr("builtins.open", broken)
    at.d("argv")
    for argv in (("backup",), ("drill",)):
        code, out = run(capsys, *argv)
        assert code == 1 and f"{min(bad)} cannot be read (Input/output error)" in out and "ccbridge store backup --to DIR" in out, out
    assert "stop barman" not in at.read("argv") and "barman backup" not in at.read("argv")
    bad.update(glob.glob(at.to + "/store/meta/*"))
    got = rows(capsys)
    assert got["files"][0] == "FAIL" and "cannot be read" in got["files"][1] and {"Barman", "log", "base backup", "timers"} <= set(got), got
    assert ", full, in " in run(capsys, "backup", "--to", at.disk + "/new")[1]
    assert "files" not in rows(capsys) and run(capsys, "backup")[0] == 0


@pytest.mark.parametrize("bad", ["one copy", "damaged", "empty", "cut short", "the folder"])
@pytest.mark.parametrize("place", ["gone", "lost", "restored"])
def test_store_backup_copy_a_gap_is_told_when_the_copies_cannot_be_read(at, capsys, monkeypatch, monday, place, bad):
    """Whether there were copies cannot be known then: an error before anything is changed, not a first begin without a word."""
    assert run(capsys, "backup")[0] == 0
    meta, broken = at.to + "/store/meta", [True]
    info = glob.glob(meta + "/*")[0]
    with open(info) as fh:
        good = fh.read()

    def failing(fn, name):
        def go(p=".", *a, **k):
            if p == name and broken:
                raise OSError(errno.EIO, os.strerror(errno.EIO), p)
            return fn(p, *a, **k)
        return go
    text = {"damaged": "status=DONE\nend_time=???\n", "empty": "", "cut short": "backup_label=None\nbegin_off"}.get(bad)
    if text is not None:
        with open(info, "w") as fh:
            fh.write(text)
    elif bad == "one copy":
        monkeypatch.setattr("builtins.open", failing(open, info))
    else:
        monkeypatch.setattr(os, "listdir", failing(os.listdir, meta))
        store_backup.save(made=None)            # the last copy was made in another folder
    at.d("slot", {"gone": "f|f|f|0|21474836480\n", "lost": "t|f|t|0|21474836480\n", "restored": "t|t|f|0|21474836480\n"}[place])
    at.d("timeline", f"timeline 0000000{2 if place == 'restored' else 1}\n"), at.d("argv")
    code, out = run(capsys, "backup", "--timer")
    assert code == 1 and "cannot be read" in out and meta in out and "ccbridge store backup --to DIR" in out, out
    assert not any(x in at.read("argv") for x in (" up -d", "--drop-slot", "--reset", "barman backup"))
    assert [x["kind"] for x in said(at.home)] == ["needs-ve"]
    assert rows(capsys)["base backup"][0] == "WARN"         # `check` still shows its rows
    broken.clear()
    if text is not None:
        with open(info, "w") as fh:
            fh.write(good)
    real = store_backup.barman

    def barman(stack, *args, **kw):
        if "--reset" in args:
            at.d("slot", "t|t|f|0|21474836480\n")
        return real(stack, *args, **kw)
    monkeypatch.setattr(store_backup, "barman", barman)
    code, out = run(capsys, "backup", "--timer")
    assert code == 0 and ", full, in " in out and [x["kind"] for x in said(at.home)] == ["needs-ve", "milestone"], out


@pytest.mark.parametrize("ended", ["no room", "killed", "a drill"])
def test_store_backup_copy_an_emptied_folder_is_taken_again_after_a_failed_first_copy(at, capsys, monkeypatch, monday, ended):
    """Barman makes its folders as it starts: they are not the old content of the refused folder."""
    assert run(capsys, "backup")[0] == 0
    os.makedirs(at.to + "/store/wals")
    shutil.rmtree(at.to + "/store/meta")        # the server was older before a first copy ended
    store_backup.save(made=None)
    refuse(at, capsys)
    assert store_backup.settings()["older"] == {at.to: ["*"]} and "cannot take its log" in run(capsys, "backup")[1]
    shutil.rmtree(at.to)                        # emptied by hand
    os.mkdir(at.to)
    real = cli_store._run

    def started(argv, *a, **k):
        got = real(argv, *a, **k)
        if "up" in argv:
            os.makedirs(at.to + "/store/wals", exist_ok=True)
            if ended == "killed":
                raise KeyboardInterrupt
        return got
    with monkeypatch.context() as m:
        m.setattr(cli_store, "_run", started)
        at.d("full-disk")
        if ended == "killed":
            with pytest.raises(KeyboardInterrupt):
                cli.main(["store", "backup"])
        else:
            code, out = run(capsys, "drill" if ended == "a drill" else "backup")
            assert code == 1 and "cannot take its log" not in out, out
    os.unlink(at.fake + "/full-disk")
    assert os.path.isdir(at.to + "/store/wals")
    code, out = run(capsys, "backup")
    assert code == 0 and ", full, in " in out, out


def test_store_backup_copy_a_folder_refused_while_its_disk_was_away_is_not_begun_anew(at, capsys, monday):
    """Its copies were not seen then, so its empty mount point is no new folder; once they were seen it is known by them."""
    assert run(capsys, "backup")[0] == 0
    os.rename(at.to, at.root + "/away"), os.mkdir(at.to)
    at.d("log", f"0 {SAID}{AHEAD}\n")
    assert run(capsys, "backup", "--to", at.disk + "/new")[0] == 0
    at.d("log")
    assert "cannot take its log" in run(capsys, "backup", "--to", at.to)[1] and os.listdir(at.to) == []
    os.rmdir(at.to), os.rename(at.root + "/away", at.to)
    assert "cannot take its log" in run(capsys, "backup", "--to", at.to)[1]
    assert store_backup.settings()["older"][at.to] == ["20260101T000000"]
    shutil.rmtree(at.to)                        # emptied now, after it was seen
    assert ", full, in " in run(capsys, "backup", "--to", at.to)[1]


@pytest.mark.parametrize("copies", [False, True])
def test_store_backup_copy_an_emptied_folder_is_new_when_the_old_complaint_is_read_again(at, capsys, monday, copies):
    """Barman's complaint stays in its container's log and is read a second time, when the folder that it was about is empty."""
    assert run(capsys, "backup")[0] == 0
    if not copies:                              # the server was older before a first copy ended
        os.makedirs(at.to + "/store/wals")
        shutil.rmtree(at.to + "/store/meta")
        store_backup.save(made=None)
    ids = store_older._copies(at.to) if copies else ["*"]
    refuse(at, capsys)
    assert store_backup.settings()["older"] == {at.to: ids}
    shutil.rmtree(at.to), os.mkdir(at.to)       # emptied by hand
    if copies:
        assert run(capsys, "backup", "--to", at.disk + "/new")[0] == 0
    store_backup.save(to=at.to, looked=0)
    at.d("log", f"0 {SAID}{AHEAD}\n")
    store_older.look(at.stack, at.to)           # reads it, and does not refuse the empty folder
    at.d("log")
    assert store_backup.settings()["older"] == {at.to: ids}
    code, out = run(capsys, "backup", "--to", at.to)
    assert code == 0 and ", full, in " in out, out


def test_store_backup_copy_an_emptied_folder_that_was_begun_anew_can_be_refused_again(at, capsys, monday):
    """Known by its old copies, emptied, begun: a server put back once more before a copy ended is seen by the content alone."""
    assert run(capsys, "backup")[0] == 0
    refuse(at, capsys)
    shutil.rmtree(at.to), os.makedirs(at.to + "/store/wals")
    at.d("log", f"0 {SAID}{AHEAD}\n"), store_backup.save(looked=0)
    with pytest.raises(store.StoreError, match="cannot take its log"):
        store_older.look(at.stack, at.to)


@pytest.mark.parametrize("before", [False, True])
def test_store_backup_copy_a_refused_folder_stays_refused_after_a_failed_copy_on_its_mount_point(at, capsys, monday, before):
    """Refused without copies, its disk away, a first copy on the empty mount point that fails, the disk back. `before`: remembered by an
    older ccbridge, which left no mark."""
    assert run(capsys, "backup")[0] == 0
    os.makedirs(at.to + "/store/wals")
    shutil.rmtree(at.to + "/store/meta")
    store_backup.save(made=None)
    refuse(at, capsys)
    mark = os.path.join(at.to, "store", store_older.MARK)
    assert os.path.isfile(mark)
    if before:
        os.unlink(mark)
        assert run(capsys, "backup")[0] == 1    # this one's next try leaves it
    os.rename(at.to, at.root + "/away"), os.mkdir(at.to)
    at.d("full-disk")
    code, out = run(capsys, "backup")
    assert code == 1 and "cannot take its log" not in out and store_backup.settings()["older"] == {at.to: []}, out
    os.unlink(at.fake + "/full-disk")
    shutil.rmtree(at.to), os.rename(at.root + "/away", at.to)
    stays_refused(at, capsys)                   # its last step: emptied by hand it is a new folder


def test_store_backup_copy_a_place_held_for_a_moment_is_not_followed(at, monkeypatch):
    """A receiver that the server refuses holds the place for a moment: one look that finds it held proves nothing."""
    looks = [True, False, False, True, True, False]
    monkeypatch.setattr(store_backup, "barman", lambda *a, **k: "")
    monkeypatch.setattr(store_backup.time, "sleep", lambda s: None)
    monkeypatch.setattr(store_backup, "slot", lambda stack: {"active": looks.pop(0), "lost": False})
    assert store_backup._until_active(at.stack)["active"] and looks == [False]


@pytest.mark.parametrize("state", ["t|f|t|99|100", "f|f|f|0|100"])
def test_store_backup_copy_tells_the_gap_after_a_failed_full_copy(at, capsys, monkeypatch, monday, state):
    assert run(capsys, "backup")[0] == 0
    at.d("slot", state), at.d("full-disk")
    real = store_backup._up
    monkeypatch.setattr(store_backup, "_up", lambda *a: (real(*a), at.d("slot", "t|t|f|0|100")))
    assert run(capsys, "backup", "--timer")[0] == 1
    assert rows(capsys)["log"] == ("WARN", "followed again after a gap, but no full copy was made since: ccbridge store backup")
    os.unlink(at.fake + "/full-disk")
    assert ", full, in " in run(capsys, "backup", "--timer")[1]
    assert ", incremental, in " in run(capsys, "backup", "--timer")[1]
    assert [x["kind"] for x in said(at.home)] == ["needs-ve", "milestone"] and rows(capsys)["log"][0] == "OK"


def test_store_backup_gap_is_not_hidden_by_a_drill(at, capsys):
    """Starting Barman's container makes a missing place anew: the drill must not, or `backup` never sees that it was gone."""
    assert run(capsys, "backup")[0] == 0
    at.d("argv"), at.d("slot", "f|f|f|0|100")
    code, out = run(capsys, "drill")
    assert code == 1 and "Barman's place in the server's log is lost: ccbridge store backup" in out and " up -d" not in at.read("argv"), out


def test_store_backup_copy_refuses_the_servers_own_folder(at, capsys):
    os.symlink(at.stack, at.root + "/link")
    os.mkdir(at.root + "/elsewhere"), os.symlink(at.root + "/elsewhere", at.stack + "/data")
    for to in ("s", "s/data", "s/data/barman", "s/run", "link/data", "elsewhere/x", "", "h/store", "h"):
        code, out = run(capsys, "backup", "--to", os.path.join(at.root, to))
        assert code == 1 and "cannot be the backup's folder" in out, (to, out)
    os.rename(at.stack, at.root + "/x-drill")           # the drill removes `<folder>-drill`
    with pytest.raises(store.StoreError, match="must lie apart"):
        store_backup._fit(at.root + "/x-drill", at.root + "/x")
    os.rename(at.root + "/x-drill", at.stack)
    assert " up -d" not in at.read("argv") and not os.path.exists(at.home + "/store/backup.json") and not os.listdir(at.root + "/elsewhere")
    assert run(capsys, "backup", "--to", at.root + "/s-other")[0] == 0         # a like name is another folder


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("argv", [["backup", "--timer"], ["drill", "--timer"]])
def test_store_backup_copy_a_remembered_folder_that_is_gone_is_an_error(at, capsys, argv, empty):
    """The disk is not mounted: its mount point is there, as the folder's parent or as the folder itself."""
    assert run(capsys, "backup")[0] == 0
    os.rename(at.to, at.root + "/away"), at.d("argv")
    if empty:
        os.mkdir(at.to)
    code, out = run(capsys, *argv)
    assert code == 1 and f"the backups in {at.to} are gone: is the backup disk mounted?" in out and " up -d" not in at.read("argv"), out
    assert [x["kind"] for x in said(at.home)] == ["needs-ve"] and os.path.exists(at.to) == empty
    if empty:
        os.rmdir(at.to)
    os.rename(at.root + "/away", at.to)
    assert run(capsys, "backup")[0] == 0
    shutil.rmtree(at.to)
    assert ", full, in " in run(capsys, "backup", "--to", at.disk + "/new")[1]


@pytest.mark.parametrize("breaks", [lambda at: os.unlink(at.home + "/store/server.json"), lambda at: os.unlink(at.home + "/store/backup.json"),
                                    lambda at: at.d("broken")])
def test_store_backup_drill_by_timer_tells_every_failure(at, capsys, breaks):
    assert run(capsys, "backup")[0] == 0
    breaks(at)
    assert run(capsys, "drill", "--timer")[0] == 1
    lines = said(at.home)
    assert [x["kind"] for x in lines] == ["needs-ve"] and "restore drill" in lines[0]["msg"]


def test_store_backup_rows_name_what_is_wrong_and_the_one_command(at, capsys, monkeypatch):
    assert run(capsys, "backup")[0] == 0 and run(capsys, "dump")[0] == 0 and run(capsys, "drill")[0] == 0 and run(capsys, "timers", "install")[0] == 0
    monkeypatch.setattr(store_backup, "FREE_LOW", 1)
    monkeypatch.setattr(store_backup, "FREE_MIN", 0)
    good = rows(capsys)
    assert {v[0] for v in good.values()} == {"OK"} and len(good) == 7 and run(capsys, "check")[0] == 0, good

    def bad(name, level, ends):
        got = rows(capsys)
        assert got[name][0] == level and got[name][1].endswith(ends), got[name]
        assert run(capsys, "check")[0] == 1
        assert [k for k, v in got.items() if v[0] != "OK"] == [name], got
    at.d("away"), bad("Barman", "FAIL", "its container does not run: ccbridge store backup"), os.unlink(at.fake + "/away")
    at.d("check", GOOD.replace("OK", "FAILED", 1)), bad("Barman", "FAIL", "postgresql: ccbridge store backup"), at.d("check", GOOD)
    at.d("slot", "t|f|t|5|100"), bad("log", "FAIL", ": ccbridge store backup (a new place and a full copy)")
    at.d("slot", "f|f|f|0|100"), bad("log", "FAIL", ": ccbridge store backup (a new place and a full copy)")
    at.d("slot", "t|f|f|1000000|100000000"), bad("log", "WARN", "nobody fetches the server's log, 1 MB of at most 100 wait: ccbridge store backup")
    at.d("slot", "t|t|f|60|100"), bad("log", "WARN", "wait"), at.d("slot", "t|t|f|1|-1")
    monkeypatch.setattr(store_backup, "FREE_LOW", 1e18), bad("folder", "WARN", "GB free: ccbridge store backup --drop-oldest")
    monkeypatch.setattr(store_backup, "FREE_MIN", 1e18), bad("folder", "FAIL", "GB free: ccbridge store backup --drop-oldest")
    monkeypatch.setattr(store_backup, "FREE_MIN", 0), monkeypatch.setattr(store_backup, "FREE_LOW", 1)
    old = time.time() - 30 * 3600
    os.utime(at.stack + "/dump/roles.sql", (old, old)), bad("dump", "WARN", "made 30 h ago: ccbridge store dump"), os.utime(at.stack + "/dump/roles.sql")
    info = at.to + "/store/meta/20260101T000000-backup.info"
    text = open(info).read()
    open(info, "w").write(re.sub("end_time=.*", "end_time=2026-01-01 00:00:00.500000+00:00", text)), bad("base backup", "WARN", " days ago: ccbridge store backup")
    open(info, "w").write(text.replace("DONE", "FAILED")), bad("base backup", "WARN", "none yet: ccbridge store backup"), open(info, "w").write(text)
    store_backup.save(drill={"at": time.time() - 41 * 86400, "ok": True, "text": "x"}), bad("restore drill", "WARN", "the last one was 41 days ago: ccbridge store drill")
    store_backup.save(drill={"at": time.time(), "ok": True, "text": "x"})
    os.unlink(at.fake + "/on"), bad("timers", "WARN", ": ccbridge store timers install")


def test_store_backup_drop_oldest_removes_and_takes_none(at, capsys):
    assert run(capsys, "backup")[0] == 0
    at.d("argv")
    assert run(capsys, "backup", "--drop-oldest")[0] == 0
    assert "barman delete store oldest" in at.read("argv") and "barman backup" not in at.read("argv")


def test_store_backup_doctor(at, capsys, monkeypatch):
    """Off and never begun: nothing is looked at. Begun: its rows, also with the store off."""
    out = []
    cli_store.doctor_rows({"store": "off"}, lambda *a: out.append(a))
    assert len(out) == 1 and at.read("argv") == ""
    assert run(capsys, "check")[0] == 1
    store_backup.doctor_rows({"store": "on"}, lambda *a: out.append(a))
    assert out[1] == ("WARN", "store backup", "not started: ccbridge store backup")
    assert run(capsys, "backup")[0] == 0
    at.d("away")
    out.clear()
    cli_store.doctor_rows({"store": "off"}, lambda *a: out.append(a))
    assert ("FAIL", "store backup: Barman", "its container does not run: ccbridge store backup") in out and len(out) == 8
    os.unlink(at.home + "/store/server.json")
    out.clear()
    cli_store.doctor_rows({"store": "off"}, lambda *a: out.append(a))
    assert out[-1][:2] == ("FAIL", "store backup") and "ccbridge store setup" in out[-1][2]


def test_store_backup_dump_is_whole_or_the_old_one_stays(at, capsys):
    assert run(capsys, "dump")[0] == 0
    d = at.stack + "/dump"
    assert sorted(os.listdir(d)) == ["factory.dump", "roles.sql", "shop.dump"] and {stat.S_IMODE(os.stat(f"{d}/{f}").st_mode) for f in os.listdir(d)} == {0o600}
    open(d + "/factory.dump", "w").write("yesterday")
    at.d("nodump")
    code, out = run(capsys, "dump", "--timer")
    assert code == 1 and "the dump of factory failed: pg_dump: error: no" in out
    assert open(d + "/factory.dump").read() == "yesterday" and len(os.listdir(d)) == 3
    assert [x["kind"] for x in said(at.home)] == ["needs-ve"]


def test_store_backup_a_failure_by_hand_is_printed_only(at, capsys):
    at.d("full-disk")
    code, out = run(capsys, "backup")
    assert code == 1 and "No space left on device" in out and not said(at.home)
    assert run(capsys, "backup", "--timer")[0] == 1 and [x["kind"] for x in said(at.home)] == ["needs-ve"]


@pytest.mark.parametrize("breaks, says", [
    (lambda at: at.d("broken"), "restoring it failed: no such backup"),
    (lambda at: at.d("back", LIVE.replace("tasks|3", "tasks|2")), "the restored copy differs: public.tasks: 3 live, 2 restored"),
    (lambda at: at.d("back", LIVE.replace("event|9", "event|8")), "the restored copy differs: newest event: 9 live, 8 restored"),
    (lambda at: at.d("back", "public.events|7\nnewest event|9\n"), "public.tasks: 3 live, none restored"),
    (lambda at: (at.d("back"), at.d("live")), "it holds no table at all")])
def test_store_backup_drill_failure_is_for_ve_and_leaves_nothing(at, capsys, breaks, says):
    assert run(capsys, "backup")[0] == 0
    breaks(at)
    for argv in (["drill"], ["drill", "--timer"]):
        code, out = run(capsys, *argv)
        assert code == 1 and says in out, out
    lines = said(at.home)
    assert [x["kind"] for x in lines] == ["needs-ve"] * 2 and all(len(x["msg"]) < 200 for x in lines)
    assert os.listdir(at.disk) == ["barman"] and rows(capsys)["restore drill"][0] == "FAIL"


def test_store_backup_copy_that_made_none_is_a_failure(at, capsys):
    assert run(capsys, "backup")[0] == 0
    at.d("idle")
    code, out = run(capsys, "backup")
    assert code == 1 and "no new base backup is in " + at.to in out and "base backup: " not in out, out


def test_store_backup_drill_builds_the_image_first(at, capsys):
    """After an update of ccbridge the image is another one: Docker would ask the internet for it, and the drill fail for no reason."""
    assert run(capsys, "backup")[0] == 0
    at.d("argv")
    assert run(capsys, "drill")[0] == 0
    argv = at.read("argv")
    assert -1 < argv.find("up -d --no-deps barman") < argv.find("run --rm --pull never ")
    at.d("slot", "t|f|t|1000|21474836480\n")
    code, out = run(capsys, "drill")
    assert code == 1 and "Barman does not follow the server's log: ccbridge store backup" in out, out


def test_store_backup_drill_has_the_copy_read_only_and_no_live_server(at, capsys):
    assert run(capsys, "backup")[0] == 0
    at.d("writer"), at.d("argv")                # one try meets a writer: it is tried again, the writer is not kept waiting
    os.makedirs(at.to + "-drill/data/old")      # a killed drill's
    code, out = run(capsys, "drill")
    assert code == 0 and "2 tables, 10 rows" in out and at.read("sql").count("SHARE MODE NOWAIT") == 2, out
    line = [ln for ln in at.read("argv").splitlines() if ln.startswith("run ")][0]
    assert re.findall(r"-v (\S+)", line) == [f"{at.to}:/backup:ro", f"{at.to}-drill:/drill"] and "--network none" in line and "--read-only" in line
    assert at.read("argv").count("rm -f -v ccbridge-store-drill-") == 2 and os.listdir(at.disk) == ["barman"]
    assert [x["kind"] for x in said(at.home)] == ["milestone"]


def test_store_backup_drill_stopped_midway_leaves_nothing(at, capsys):
    assert run(capsys, "backup")[0] == 0
    at.d("slow")
    code = ("import sys\nfrom ccbridge import cli, orch_base, store_backup\norch_base.refuse_inside_worker = lambda *a, **k: None\n"
            "sys.exit(cli.main(['store', 'drill']))")
    p = subprocess.Popen([sys.executable, "-c", code], env=dict(os.environ, PYTHONPATH=store_cluster.ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    end = time.monotonic() + 30
    while not os.path.exists(at.fake + "/restoring"):
        assert p.poll() is None and time.monotonic() < end, p.stdout.read()
        time.sleep(0.05)
    assert sorted(os.listdir(at.disk)) == ["barman", "barman-drill"]
    p.send_signal(signal.SIGTERM)
    assert p.wait(30) == 143, p.stdout.read()
    p.stdout.close()
    assert os.listdir(at.disk) == ["barman"] and at.read("argv").splitlines()[-1].startswith("rm -f -v ccbridge-store-drill-")


@pytest.mark.parametrize("listed, bad", [
    ("4 5 6", 0), ("5 6 7", 1), ("5", 1), ("", 2), ("5 6x", 1), ("5 6 rubbish", 1)])
def test_store_backup_xlog_list_is_held_against_the_files(at, capsys, listed, bad):
    """Pieces 5 (the newest base backup's first) and 6 are on the disk; 4 is older, so its file may be gone. `x`: another size."""
    assert run(capsys, "backup")[0] == 0
    names = {n: f"{int(n):024X}" for n in "4567"}
    os.makedirs(f"{at.to}/store/wals/{names['5'][:16]}")
    for n in "56":
        with open(f"{at.to}/store/wals/{names[n][:16]}/{names[n]}", "w") as fh:
            fh.write("12345")
    at.d("list", "".join(f"{names[x[0]]}\t{6 if x[1:] else 5}\t1.0\tNone\tNone\n" if x[0] in names else x + "\n" for x in listed.split()))
    code, out = run(capsys, "drill")
    assert "--skip-archive-wal" in open(os.path.join(store_cluster.ROOT, "deploy/postgres/barman/drill.sh")).read().partition("\nbarman restore ")[2].splitlines()[0]
    assert ("list of the log was missing: made anew" in out) and code == (1 if bad else 0), out
    if bad:
        assert f"list of the log is damaged, {bad} entries are not as the files: docker compose" in out and said(at.home)[-1]["kind"] == "needs-ve", out


def test_store_backup_drill_event_with_the_store_on(at, capsys, monkeypatch):
    """With config store=on the failure is an open event in the table."""
    client = store_cluster.client()
    monkeypatch.setattr(store, "client_dir", lambda: client)
    home = at.root + "/on"
    db = store_both.turn_on(home)
    try:
        monkeypatch.setenv("CCBRIDGE_HOME", home)
        store_backup.save(to=at.to)
        os.mkdir(at.to)
        at.d("broken")
        shutil.copy(at.stack + "/compose.yaml", at.root)
        assert run(capsys, "drill")[0] == 1
        assert db.admin("SELECT kind, level, closed_at IS NULL FROM events WHERE kind = 'needs-ve'") == [("needs-ve", "error", True)]
    finally:
        store.close()
        db.drop()


def test_store_backup_timers_are_installed_and_removed_by_command(at, capsys):
    units = at.root + "/units"
    assert run(capsys, "timers", "status")[0] == 1
    code, out = run(capsys, "timers", "install")
    assert code == 0 and len(os.listdir(units)) == 6, out
    names = [f"ccbridge-store-{n}.timer" for n in ("backup", "dump", "drill")]
    assert f"--user enable --now {' '.join(names)}" in at.read("calls")
    for n, when in (("backup", "*-*-* 02:30:00"), ("dump", "*-*-* 03:00:00"), ("drill", "*-*-01 04:00:00")):
        timer, service = (open(f"{units}/ccbridge-store-{n}.{k}").read() for k in ("timer", "service"))
        assert f"OnCalendar={when}\nPersistent=true\n" in timer and "WantedBy=timers.target" in timer
        assert re.search(rf'^ExecStart=":.*/bin/ccbridge" store {n} --timer$', service, re.M) and "Type=oneshot" in service
        assert f'Environment="CCBRIDGE_HOME={at.home}"' in service and "sEcReT" not in service and autostart_linux.MARK not in service
    assert run(capsys, "timers", "status") == (0, "timers: backup, dump, drill are on\n")
    assert run(capsys, "timers", "uninstall")[0] == 0 and os.listdir(units) == [] and f"disable --now {' '.join(names)}" in at.read("calls")
    assert run(capsys, "timers", "uninstall") == (0, "no timer was installed\n")


def test_store_backup_timers_that_systemd_refuses(at, capsys, monkeypatch):
    at.d("deaf")
    assert run(capsys, "timers", "install")[0] == 1 and "no answer" in autostart_timers.row()[2]
    monkeypatch.setattr(proctree, "_linux", lambda: False)
    assert run(capsys, "timers", "install")[0] == 2


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd-analyze, to read the timers as systemd does")
def test_store_backup_timers_are_valid_for_systemd(at, capsys):
    assert run(capsys, "timers", "install")[0] == 0
    r = subprocess.run(["systemd-analyze", "--user", "verify"] + [f"{at.root}/units/{f}" for f in os.listdir(at.root + "/units")], capture_output=True, text=True, timeout=60)
    assert "ccbridge-store" not in r.stdout + r.stderr, r.stderr


def test_store_backup_a_worker_may_only_look(at, capsys, monkeypatch):
    def no():
        raise orch_base.OrchestratorError("refused: a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", no)
    for argv in (["backup"], ["dump"], ["drill"], ["timers", "install"]):
        assert "refused: a worker" in run(capsys, *argv)[1]
    assert at.read("argv") == "" and "refused" not in run(capsys, "check")[1]


def test_store_backup_skip_without_docker_says_why(monkeypatch):
    import store_docker
    monkeypatch.setattr(store_docker.box_hides, "inside", lambda: False)
    monkeypatch.setenv("PATH", "/nonexistent")
    assert "needs Docker" in store_docker.why_not() and "there is no `docker`" in store_docker.why_not()


def test_store_backup_skip_in_a_box_also_with_dockers_socket(monkeypatch):
    """Docker mounts the machine's /tmp, not the box's: the tests failed there and left folders of root behind."""
    import store_docker
    monkeypatch.setattr(store_docker.store_cluster, "_docker", lambda *a: types.SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(store_docker.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(store_docker.box_hides, "inside", lambda: True)
    assert "needs Docker" in store_docker.why_not() and store_docker.box_hides.MARK in store_docker.why_not()
    monkeypatch.setattr(store_docker.box_hides, "inside", lambda: False)
    assert store_docker.why_not() == ""


def test_store_backup_counts_and_moment_are_one_state(store_db):
    """The drill's SQL on a real server: every table, the newest event, and no writer between the count and the named moment."""
    db = store_db() if callable(store_db) else store_db
    db.admin("INSERT INTO events (kind, from_role, actor, trust, text) VALUES ('system', 'ccbridge', 'test', 'ccbridge', 'x')")
    import psycopg2
    c = psycopg2.connect(host=db.up["run"], user="postgres", dbname=db.name)
    try:
        k = c.cursor()
        k.execute(store_drill.COUNTS.split(";\n")[0].replace("%", "%%") if False else store_drill.COUNTS.split(";\n")[0])
        have = store_drill._facts("\n".join(r[0] for r in k.fetchall()))
        k.execute(store_drill.COUNTS.split(";\n")[1])
        assert have["public.events"] == "1" and "public.tasks" in have and int(k.fetchone()[0].split("|")[1]) >= 1
        c.rollback()
        k.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")
        assert k.fetchone()[0] == len(have)
        c.rollback()
        w = psycopg2.connect(host=db.up["run"], user="postgres", dbname=db.name)
        try:
            w.cursor().execute("INSERT INTO counters VALUES ('x', 1)")
            lock = store_drill.MOMENT.partition("BEGIN;\n")[2].partition("END $$;")[0] + "END $$;"
            with pytest.raises(psycopg2.errors.LockNotAvailable):
                k.execute(lock)
        finally:
            w.close()
    finally:
        c.close()
