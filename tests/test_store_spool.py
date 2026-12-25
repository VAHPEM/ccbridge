# -*- coding: utf-8 -*-
"""ccbridge/store_spool.py against the suite's PostgreSQL: a record written while the server is away waits as a file, comes in once, in
order, never twice, also after SIGKILL at any point of the writer or of the intake; what is signed wrongly or damaged stops nothing."""
import datetime
import errno
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time

import pytest

from ccbridge import jobs, store, store_spool

KEY = b"k" * 32
TASK = "INSERT INTO tasks (id, kind, title, state, doc, created, updated) VALUES ('a', 'task', 't', 'open', '{}', now(), now())"
JOB = ("INSERT INTO jobs (id, task_id, kind, state, host, runner_pid, runner_start, spool_key, doc, created) "
       "VALUES (%(id)s, 'a', 'claude', 'running', %(host)s, %(pid)s, %(start)s, %(key)s, '{\"n\": 1}', now())")
END = {"state": "done", "result": {"ok": True}, "doc": {"m": 2}}


def add_job(w, jid):
    with w.transaction() as tx:
        tx.run(JOB, {"id": jid, "host": store.host(), "pid": os.getpid(), "start": jobs.proc_start(os.getpid()), "key": KEY})


@pytest.fixture
def w(store_db):
    w = store.writer("pane 1")
    with w.transaction() as tx:
        tx.run(TASK)
    add_job(w, "j1")
    return w


@pytest.fixture
def away(store_db):
    """`away(True)`: no server answers for this home; `away(False)`: it is back."""
    p = store.folder() / "server.json"
    real = p.read_text()

    def switch(off):
        store.close()
        p.write_text(json.dumps(dict(json.loads(real), run=str(p.parent / "nowhere"))) if off else real)
    return switch


def job(jid="j1"):
    with store.reader() as r:
        return r.one("SELECT id, state, result, ended, now_text, doc, version FROM jobs WHERE id = %(id)s", {"id": jid})


def events(jid="j1", kind="milestone"):
    with store.reader() as r:
        return r.all("SELECT * FROM events WHERE job_id = %(id)s AND kind = %(kind)s ORDER BY id", {"id": jid, "kind": kind})


def problems():
    with store.reader() as r:
        return [e["text"] for e in r.all("SELECT text FROM events WHERE kind = 'problem' ORDER BY id")]


def said(i):
    return [{"kind": "milestone", "from_role": "builder", "text": str(i)}]


def texts(jid="j1"):
    return [e["text"] for e in events(jid)]


def files():
    """The records that wait (not the half files of killed writers)."""
    d = store_spool.folder()
    return sorted(x for x in os.listdir(d) if not x.startswith(".")) if d.is_dir() else []


def iso(s=0):
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=s)).isoformat()


def test_store_spool_once_waits_while_the_server_is_away_and_comes_in_once_in_order(w, away):
    s = store_spool.Spool("j1", KEY)
    away(True)
    for i in range(12):
        s.put({"now_text": f"step {i}"}, said(i))
    assert s.save(dict(END, ended=iso()), said(12)) is False            # the runner's end: it waits, nothing is lost
    assert len(files()) == 13 and "the store is down" in store_spool.take()["later"] and len(files()) == 13
    away(False)
    assert store_spool.take() == {"taken": 13, "refused": [], "later": None} and files() == []
    assert texts() == [str(i) for i in range(13)]
    j = job()
    assert (j["state"], j["result"], j["doc"], j["now_text"]) == ("done", {"ok": True}, {"n": 1, "m": 2}, "step 11") and j["ended"]
    assert store_spool.take()["taken"] == 0 and len(texts()) == 13


def test_store_spool_once_a_file_that_comes_back_adds_nothing(w):
    name = store_spool.Spool("j1", KEY).put(dict(END, ended=iso()), said(1))
    data = (store_spool.folder() / name).read_bytes()
    assert store_spool.take()["taken"] == 1
    before = job()
    (store_spool.folder() / name).write_bytes(data)                     # as if the kill came between commit and delete
    store_spool.take()
    assert files() == [] and texts() == ["1"] and job() == before


def test_store_spool_once_the_runner_saves_and_takes_what_waited_before(w):
    s = store_spool.Spool("j1", KEY)
    s.put(None, said(1))
    assert s.save({"state": "running"}, said(2)) is True
    assert files() == [] and texts() == ["1", "2"] and {e["actor"] for e in events()} == {"job j1"}


CHILD = r"""
import os, signal, sys
from ccbridge import jobs, store, store_spool as sp
point, jid, how = sys.argv[1:4]
def die(*a, **k): os.kill(os.getpid(), signal.SIGKILL)
if point == "before the name": os.rename = die
if point == "before the row": sp._take_one = die
if point == "in the transaction":
    real = sp.apply
    def apply(*a):
        real(*a); die()
    sp.apply = apply
if point == "after the commit": os.unlink = die
if how == "take":
    sp.take(store.Writer("intake"))
else:
    with store.Writer("test").transaction() as tx:
        tx.run("UPDATE jobs SET runner_pid = %(p)s, runner_start = %(s)s WHERE id = %(id)s",
               {"p": os.getpid(), "s": jobs.proc_start(os.getpid()), "id": jid})
    s = sp.Spool(jid, b"k" * 32)
    for i in range(1, int(how) + 1):
        s.save({"now_text": str(i)}, [{"kind": "milestone", "from_role": "builder", "text": str(i)}])
        print(i, flush=True)
"""


def child(db, *args):
    return subprocess.Popen([sys.executable, "-c", CHILD, *args], env=db.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


@pytest.mark.parametrize("point,left", [("before the name", 0), ("before the row", 1), ("in the transaction", 1), ("after the commit", 1)])
def test_store_spool_once_kill_of_the_runner_at_each_point(w, store_db, point, left):
    p = child(store_db, point, "j1", "1")
    out, err = p.communicate(timeout=60)
    assert p.returncode == -signal.SIGKILL and out == "", err
    assert len(files()) == left and len(texts()) == (1 if point == "after the commit" else 0)
    for _ in range(2):
        assert store_spool.take()["later"] is None
    assert texts() == ["1"] * left and job()["now_text"] == ("1" if left else None) and files() == []


@pytest.mark.parametrize("point", ["in the transaction", "after the commit"])
def test_store_spool_once_kill_of_the_intake(w, store_db, point):
    s = store_spool.Spool("j1", KEY)
    for i in range(3):
        s.put(None, said(i))
    p = child(store_db, point, "j1", "take")
    _, err = p.communicate(timeout=60)
    assert p.returncode == -signal.SIGKILL and len(files()) == 3, err
    store_spool.take()
    assert texts() == ["0", "1", "2"] and files() == []


def test_store_spool_once_kill_at_any_moment_while_two_intakes_run(w, store_db):
    """Runners killed at different moments, two intakes beside them: every record that `save` came back from is there, once, in order."""
    names, stop, bad = [f"r{i}" for i in range(8)], threading.Event(), []
    for n in names:
        add_job(w, n)

    def intake():
        try:
            while not stop.is_set():
                bad.extend(store_spool.take(store.Writer("intake"))["refused"])
        except Exception as e:  # noqa: BLE001 - the test shows it
            bad.append(repr(e))
        finally:
            store.close()
    ts = [threading.Thread(target=intake) for _ in range(2)]
    for t in ts:
        t.start()
    safe = {}
    try:
        for i, (n, p) in enumerate([(n, child(store_db, "-", n, "100000")) for n in names]):
            first = p.stdout.readline()                                 # it is at work
            time.sleep(0.013 * i)
            p.kill()
            rest = p.stdout.read()                                      # not `communicate`: it misses what `readline` has buffered
            assert p.wait(60) == -signal.SIGKILL and first, p.stderr.read()
            p.stdout.close(), p.stderr.close()
            safe[n] = int((first + rest).split("\n")[-2])               # the last whole line
    finally:
        stop.set()
        for t in ts:
            t.join()
    store_spool.take()
    assert not bad and files() == []
    for n in names:
        got = [int(x) for x in texts(n)]
        assert got == list(range(1, len(got) + 1)) and safe[n] <= len(got) <= safe[n] + 1, n


def test_store_spool_once_refused_files_stay_are_shown_once_and_stop_nothing(w, monkeypatch):
    d, s = store_spool.folder(), store_spool.Spool("j1", KEY)
    add_job(w, "j2")
    wrong = store_spool.Spool("j1", b"x" * 32).put({"state": "done", "ended": iso()})
    text = (d / s.put(None, said(1))).read_text()
    (d / "j2-5.json").write_text(text)                                  # one job's record under another job's name
    (d / "j2-6.json").write_text("[" * 100000)
    (d / "nojob-7.json").write_text(text)
    os.symlink(store.folder() / "factory.pass", d / "j2-8.json")
    os.mkfifo(d / "j2-9.json")
    (d / "notes.txt").write_text("x")
    monkeypatch.setattr(store_spool, "MAX", 200000)
    (d / "j2-10.json").write_text("x" * 200001)
    got = store_spool.take()
    assert got["taken"] == 1 and got["later"] is None
    why = dict(got["refused"])
    assert set(why) == {wrong, "j2-5.json", "j2-6.json", "nojob-7.json", "j2-8.json", "j2-9.json", "j2-10.json", "notes.txt"}
    assert (why[wrong], why["j2-10.json"], why["nojob-7.json"]) == ("wrong signature", "too big", "no such job")
    assert job()["state"] == "running" and texts() == ["1"] and job("j2")["version"] == 1 and texts("j2") == []
    assert len(problems()) == 8
    store_spool.take()
    assert len(problems()) == 8 and set(files()) == set(why)
    assert store_spool.jobs_waiting() == {"j1", "j2", "nojob"}


def test_store_spool_once_a_record_sets_only_a_runners_columns(w):
    s = store_spool.Spool("j1", KEY)
    for change, ev in (({"task_id": "b"}, []), ({"spool_key": "x"}, []), ({"ended": iso()}, []), ({}, [{"kind": "state", "text": "x"}]),
                       ({}, [dict(said(1)[0], trust="orchestrator")]), ({}, [dict(said(1)[0], job_id="j2")]),
                       ({"state": "done", "ended": "2026-12-01T00:00:00"}, [])):
        with pytest.raises(ValueError):
            s.put(change, ev)
    assert files() == []
    s.put(None, [dict(said(1)[0], kind="nonsense")])                    # the database refuses it: shown, and the next one comes in
    s.put({"state": "done", "ended": iso(3600)}, said(2))
    got = store_spool.take()
    assert got["taken"] == 1 and len(got["refused"]) == 1 and texts() == ["2"]
    assert job()["ended"] <= datetime.datetime.now(datetime.timezone.utc)


def test_store_spool_once_a_workers_output_cannot_make_the_end_unwritable(w):
    s = store_spool.Spool("j1", KEY)
    assert s.save({"state": "done", "ended": iso(), "result": {"t": "a\0b\ud800", "cost": float("nan")}}, said("x\0y"))
    assert job()["result"] == {"t": "ab?", "cost": None} and texts() == ["xy"]


def test_store_spool_once_a_signed_end_beats_lost_also_late(w):
    store_spool.Spool("j1", KEY).put(dict(END, ended=iso()))
    with w.transaction() as tx:
        tx.run("UPDATE jobs SET state = 'lost', ended = now() WHERE id = 'j1'")
    add_job(w, "j2")
    assert store_spool.take()["taken"] == 1
    assert (job()["state"], job()["result"]) == ("done", {"ok": True}) and job("j2")["state"] == "running"
    assert len(problems()) == 1 and "j2" in problems()[0] and "ended as done" in problems()[0]


def test_store_spool_once_an_end_that_is_there_stays(w):
    with w.transaction() as tx:
        tx.run("UPDATE jobs SET state = 'stopped', ended = now() WHERE id = 'j1'")
    store_spool.Spool("j1", KEY).put(dict(END, ended=iso()))
    assert store_spool.take()["taken"] == 1
    assert (job()["state"], job()["result"]) == ("stopped", {"ok": True})
    assert "had ended as stopped" in events(kind="state")[0]["text"]


def test_store_spool_once_a_held_row_waits_and_the_others_come_in(w, store_db):
    store_db.admin(f"ALTER DATABASE {store_db.name} SET lock_timeout = '100ms'")
    store.close()
    add_job(w, "j2")
    a, b = store_spool.Spool("j1", KEY), store_spool.Spool("j2", KEY)
    a.put(None, said(1))
    b.put(None, said(1))
    a.put(None, said(2))
    out = []

    def other():
        out.append(store_spool.take(store.Writer("x")))
        store.close()
    with w.transaction() as tx:
        tx.run("SELECT 1 FROM jobs WHERE id = 'j1' FOR UPDATE")
        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert out[0]["taken"] == 1 and "too long" in out[0]["later"] and out[0]["refused"] == []
    assert store_spool.take()["taken"] == 2 and texts() == ["1", "2"]


def test_store_spool_once_half_files_go_after_a_day(w):
    d = store_spool.folder()
    d.mkdir(mode=0o700)
    (d / ".old").write_text("x")
    (d / ".new").write_text("x")
    os.utime(d / ".old", (1, 1))
    assert store_spool.take() == {"taken": 0, "refused": [], "later": None} and os.listdir(d) == [".new"]


def test_store_spool_once_a_full_disk_still_writes_the_row(w, away, monkeypatch):
    s, real = store_spool.Spool("j1", KEY), os.fsync
    s.put(None, said(0))                                                # an older one waits: it goes in first

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(store_spool.os, "fsync", full)
    assert s.save({"now_text": "x"}, said(1)) is True
    assert texts() == ["0", "1"] and files() == [] and os.listdir(store_spool.folder()) == []
    away(True)
    with pytest.raises(OSError, match="No space left"):                 # neither a file nor a row: the caller hears it
        s.save(dict(END, ended=iso()), said(2))
    away(False)
    assert s.save(dict(END, ended=iso()), said(3)) is True
    assert texts() == ["0", "1", "3"] and (job()["state"], job()["result"]) == ("done", {"ok": True})

    def folder_only(fd):                                                # the file has its name; only the folder's sync fails
        return full(fd) if stat.S_ISDIR(os.fstat(fd).st_mode) else real(fd)
    monkeypatch.setattr(store_spool.os, "fsync", folder_only)
    name = s.put(None, said(4))
    assert files() == [name]
    store_spool.take()
    assert texts() == ["0", "1", "3", "4"]


def test_store_spool_once_a_folder_that_cannot_be_read_still_writes_the_row(w):
    store_spool.folder().mkdir()
    store_spool.folder().chmod(0)
    try:
        assert store_spool.Spool("j1", KEY).save(dict(END, ended=iso()), said(1)) is True
    finally:
        store_spool.folder().chmod(0o700)
    assert texts() == ["1"] and job()["state"] == "done"


def test_store_spool_once_a_full_disk_and_a_folder_that_cannot_be_changed(w):
    s, d = store_spool.Spool("j1", KEY), store_spool.folder()
    s.put(None, said(0))
    d.chmod(0o500)
    try:
        assert s.save(dict(END, ended=iso()), said(1)) is True
        assert texts() == ["0", "1"] and job()["state"] == "done" and len(files()) == 1       # the older file could not go
    finally:
        d.chmod(0o700)
    store_spool.take()
    assert texts() == ["0", "1"] and files() == []


def test_store_spool_once_every_refused_file_is_shown_in_the_end(w):
    store_spool.folder().mkdir()
    names = {f"bad{i:02d}.txt" for i in range(45)}
    for x in names:
        (store_spool.folder() / x).write_text("x")
    for n in (20, 40, 45, 45):
        assert len(store_spool.take()["refused"]) == 45 and len(problems()) == n
    assert {x for x in names if any(f" {x}:" in p for p in problems())} == names
