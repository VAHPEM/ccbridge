# -*- coding: utf-8 -*-
"""Root's daily base backup and monthly drill after the switch: `deploy/factory/ccb-backup.py` with a stand-in for `docker`. What `store check` and
`doctor` say of its runs: `test_factory_copies.py`. That the units run and the copy is restored for real: `tests/vm/guest/backup.py`."""
import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ccbridge import cli_store, store_backup, store_drill, store_rootcopy

ROOT = Path(__file__).resolve().parent.parent
PROGRAM = ROOT / "deploy" / "factory" / "ccb-backup.py"
WAL = "0000000100000000000000%02X"
STANDIN = r'''#!@PY@ -IS
import json, os, sys, time
top, args = "@TOP@", sys.argv[1:]
w = json.load(open(top + "/world.json"))
def save():
    json.dump(w, open(top + "/world.json", "w"))
text = sys.stdin.read() if "-i" in args else ""
open(top + "/calls", "a").write(json.dumps(args) + "\n")
line = " ".join(args)
if w["fail"] and w["fail"] in line:
    print("Error: told to fail", file=sys.stderr); sys.exit(1)
def info(b):
    return f"== {b['id']}-backup.info\nstatus={b['status']}\nend_time={b['end']}\nparent_backup_id={b['parent']}\nbegin_wal=@WAL@\n"
if args[0] == "ps":
    print("barman1" if "service=barman" in line else "postgres1")
elif args[0] == "inspect":
    print(json.dumps([{"Image": "sha256:abc", "Config": {"User": w["user"]}}]))
elif args[0] == "exec" and "psql" in args:
    if "invalidation_reason" in text: print(w["slot"])
    elif "pg_create_restore_point" in text: print(w["live"] + "\nlsn|0/3000028\nswitched|0/3000100")
    else: print("1")
elif args[0] == "exec" and "backup.info" in line:
    print("\n".join(info(b) for b in w["copies"]))
elif args[0] == "exec" and "xlogdb" in line:
    print(w["listed"], end="")
elif args[0] == "exec" and args[args.index("barman") if "barman" in args else 0:][1:2] == ["backup"]:
    if w["takes"]:
        w["copies"].append({"id": f"20270101T0000{len(w['copies']):02d}", "status": "DONE", "end": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                            "parent": "x" if "--incremental" in args else "None"}); save()
elif args[0] == "run":
    d = next(a.split("source=")[1].split(",")[0] for a in args if a.endswith("target=/drill"))
    open(d + "/restored", "w").write("x")
    w["drill"] = d; save()
    if w["slow"]: time.sleep(60)
    print(w["back"])
'''.replace("@WAL@", WAL % 2)
LIVE = "public.events|7\npublic.jobs|3\nnewest event|7"


def filed(sizes):
    return "".join(f"{WAL % n}\t{s}\n" for n, s in sizes.items())


def log_list(sizes):
    return "".join(f"{WAL % n}\t{s}\t1.0\tNone\tNone\n" for n, s in sizes.items())


GOOD = filed({1: 5, 2: 5}) + "==\n" + log_list({1: 5, 2: 5, 3: 5}) + "==\n" + filed({2: 5, 3: 5})       # 1 is older than the newest copy: cleared away meanwhile


@pytest.fixture(scope="module", autouse=True)
def stop_ends_the_suite():
    """`main` sets its own SIGTERM handler, here in pytest's process: left there, a stop of the suite would only fail one unrelated test."""
    before = signal.getsignal(signal.SIGTERM)
    yield
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.fixture
def b(tmp_path, monkeypatch):
    """The program, with its folders in a temporary one and `docker` a stand-in."""
    before = signal.getsignal(signal.SIGTERM)
    spec = importlib.util.spec_from_file_location("ccb_backup", PROGRAM)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.top = tmp_path
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "docker").write_text(STANDIN.replace("@PY@", sys.executable).replace("@TOP@", str(tmp_path)))
    (tmp_path / "bin" / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}/bin{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "backup" / "barman").mkdir(parents=True)
    m.BACKUP, m.STATE, m.STREAM_S, m.START_S = str(tmp_path / "backup"), str(tmp_path / "state"), 0, 0
    monkeypatch.setattr(m.os, "geteuid", lambda: 0)
    monkeypatch.setattr(m.os, "fchown", lambda fd, u, g: m.given.append((u, g)))
    m.given = []

    def put(**kw):
        p = tmp_path / "world.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()) if p.exists() else {}, **kw)))
    m.put = put
    m.calls = lambda: [json.loads(x) for x in (tmp_path / "calls").read_text().splitlines()]
    m.state = lambda: json.loads((tmp_path / "state" / "state.json").read_text())
    put(fail="", slot="t|t|f", copies=[], takes=True, user="990:991", live=LIVE, back=LIVE, listed=GOOD, slow=False)
    yield m
    signal.signal(signal.SIGTERM, before)


def copy(days=1.0, parent="None", n=0, status="DONE"):
    return {"id": f"20260101T0000{n:02d}", "status": status, "parent": parent, "end": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - days * 86400))}


def taken(b):
    return [c[c.index("backup"):] for c in b.calls() if "backup" in c and "--wait" in c]


def test_factory_backup_the_shared_words_are_ccbridges():
    """The program imports nothing of ccbridge's, so what it repeats is held against it here."""
    spec = importlib.util.spec_from_file_location("ccb_backup", PROGRAM)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert (m.COUNTS, m.MOMENT, m.FULL_DAYS) == (store_drill.COUNTS, store_drill.MOMENT, store_backup.FULL_DAYS)
    assert m.project() == cli_store.project(m.STACK) and m.STACK == cli_store.STACK and m.BACKUP == store_backup.BACKUP
    assert f"{m.STATE}/state.json" == str(store_rootcopy.STATE)
    assert "ccbridge" not in [ln.split()[1].split(".")[0] for ln in PROGRAM.read_text().splitlines() if ln.startswith(("import ", "from "))]
    switch = (ROOT / "deploy/factory/switch.sh").read_text()
    assert f"STACK={m.STACK} " in switch and f"BACKUP={m.BACKUP} " in switch and f"COPIES={m.STATE} " in switch


def test_factory_backup_takes_no_other_words(b):
    for words in ([], ["backup", "/x"], ["drill", "--full"], ["sh"]):
        assert b.main(words) == 2
    assert not (b.top / "calls").exists() and not (b.top / "state").exists()


def test_factory_backup_only_root(b, monkeypatch):
    monkeypatch.setattr(b.os, "geteuid", lambda: 1000)
    assert b.main(["backup"]) == 1 and not (b.top / "calls").exists()


def test_factory_backup_first_full_then_incremental(b, monkeypatch):
    class Monday(b.datetime.date):
        def weekday(self):
            return 0
    monkeypatch.setattr(b.datetime, "date", Monday)
    assert b.main(["backup"]) == 0
    assert taken(b) == [["backup", "--wait", "store"]] and any("switch-wal" in c for c in b.calls())
    assert b.main(["backup"]) == 0 and taken(b)[-1] == ["backup", "--incremental", "last-full", "--wait", "store"]
    assert b.main(["backup", "--full"]) == 0 and taken(b)[-1] == ["backup", "--wait", "store"]
    b.put(copies=[copy(8)])
    assert b.main(["backup"]) == 0 and taken(b)[-1] == ["backup", "--wait", "store"]
    d = b.state()["backup"]
    assert d["ok"] is True and d["good"] == d["at"] and d["free"] > 0 and "full" in d["text"]
    assert stat.S_IMODE(os.stat(b.top / "state" / "state.json").st_mode) == 0o644


def test_factory_backup_full_on_a_sunday_once(b, monkeypatch):
    class Sunday(b.datetime.date):
        def weekday(self):
            return 6
    monkeypatch.setattr(b.datetime, "date", Sunday)
    b.put(copies=[copy(2)])
    assert b.main(["backup"]) == 0 and "--incremental" not in taken(b)[-1]
    assert b.main(["backup"]) == 0 and "--incremental" in taken(b)[-1]


@pytest.mark.parametrize("world, why", [
    (dict(slot="t|f|t"), "is lost"), (dict(slot="f|f|f"), "is lost"), (dict(slot="t|f|f"), "does not follow"), (dict(takes=False), "no new base backup"),
    (dict(fail="docker-never ps"), None), (dict(fail="--wait store"), "the base backup failed: Error: told to fail"), (dict(fail="ps -q"), "docker ps failed"),
    (dict(copies=[copy(status="")]), "damaged")])
def test_factory_backup_what_goes_wrong_is_written_down(b, world, why):
    good = b.main(["backup"])
    was = b.state()["backup"]["good"]
    b.put(**world)
    code = b.main(["backup"])
    d = b.state()["backup"]
    if why is None:
        assert (good, code, d["ok"]) == (0, 0, True)
        return
    assert (good, code, d["ok"], d["good"]) == (0, 1, False, was) and why in d["text"], d


def test_factory_backup_the_drill_restores_and_leaves_nothing(b):
    b.put(copies=[copy()])
    assert b.main(["drill"]) == 0
    assert b.state()["drill"]["text"] == "2 tables, 10 rows and the newest event as on the live server"
    r = next(c for c in b.calls() if c[0] == "run")
    line = " ".join(r)
    for w in ("--network none", "--user 990:991", "--cap-drop ALL", "--read-only", f"source={b.BACKUP}/barman,target=/backup,readonly", "sha256:abc sh /usr/local/bin/drill.sh drill_"):
        assert w in line, line
    assert "/run/store" not in line and "data" not in line and b.given == [(990, 991)]
    assert os.listdir(b.BACKUP) == ["barman"] and [c for c in b.calls() if c[:2] == ["rm", "-f"]]


@pytest.mark.parametrize("world, why", [
    (dict(back="public.events|6\npublic.jobs|3\nnewest event|6"), "public.events: 7 live, 6 restored"), (dict(live="", back=""), "no table at all"),
    (dict(user="0:0"), "user id"), (dict(user=""), "user id"), (dict(fail="run --rm"), "starting its container failed"),
    (dict(listed=GOOD.replace(log_list({2: 5}), "")), "1 entries"), (dict(listed=GOOD.replace(log_list({3: 5}), log_list({3: 4}))), "1 entries"),
    (dict(listed="x"), "not understood"), (dict(slot="f|f|f"), "is lost")])
def test_factory_backup_a_drill_that_fails_says_so_and_leaves_nothing(b, world, why):
    b.put(copies=[copy()], **world)
    assert b.main(["drill"]) == 1
    d = b.state()["drill"]
    assert (d["ok"], d["good"]) == (False, None) and why in d["text"], d
    assert os.listdir(b.BACKUP) == ["barman"]


def test_factory_backup_the_drill_goes_through_no_link_and_removes_only_its_own(b):
    b.put(copies=[copy()])
    elsewhere = b.top / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept").write_text("x")
    link = Path(b.BACKUP) / "barman-drill-link"
    link.symlink_to(elsewhere)
    assert b.main(["drill"]) == 0 and link.is_symlink() and (elsewhere / "kept").exists()
    link.unlink()
    own = Path(b.BACKUP) / "barman"
    own.rmdir()
    own.symlink_to(elsewhere)
    assert b.main(["drill"]) == 1 and "plain folder" in b.state()["drill"]["text"] and (elsewhere / "kept").exists()


def test_factory_backup_a_drill_that_is_stopped_clears_up(b):
    """`systemctl stop` in the middle: its container and its folder go, and the file says it."""
    b.put(copies=[copy()], slow=True)
    code = f"""import importlib.util, os, sys
s = importlib.util.spec_from_file_location("b", {str(PROGRAM)!r}); m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
m.BACKUP, m.STATE = {b.BACKUP!r}, {b.STATE!r}
os.geteuid, os.fchown = lambda: 0, lambda *a: None
sys.exit(m.main(["drill"]))"""
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 30
        while "drill" not in _world(b) and time.monotonic() < end and p.poll() is None:
            time.sleep(0.05)
        p.terminate()
        assert p.wait(30) == 143
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert os.listdir(b.BACKUP) == ["barman"] and b.calls()[-1][:2] == ["rm", "-f"]
    assert b.state()["drill"]["text"] == "it was stopped before its end"


def _world(b):
    try:
        return json.loads((b.top / "world.json").read_text())
    except ValueError:                                      # it is being written
        return {}
