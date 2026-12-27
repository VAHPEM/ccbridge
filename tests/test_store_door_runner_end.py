# -*- coding: utf-8 -*-
"""The end of a job at the door (docs/design/STORE.md 3.1, 3.2): never lost, never counted twice, whatever goes away and whenever. The signed file is the
net: it goes only once the core has said that the record is saved, and the core takes in what a runner left behind."""
import json
import os

import pytest

import door_case
from ccbridge import config, orch_base, store, store_door, store_door_client, store_door_runner, store_door_switch, store_jobrun, store_jobs, store_spool
from test_store_door import door                                                # noqa: F401
from test_store_door_runner_rights import call, clean, job, named, runs, signed  # noqa: F401 - `clean`: a fixture

USED = {"models": [{"session": "s1", "model": "m", "in": 3, "cached": 0, "out": 5}]}


def files():
    d = config.home() / "spool"
    return sorted(p.name for p in d.glob("*.json")) if d.is_dir() else []


def ends(j, state="done"):
    j.end(state, {"status": state, "usage": USED}, exit_code=0)


def once(db, j, state="done", holds=True):
    """The job ended one time, with one end, one usage and nothing left over."""
    assert db.admin("SELECT state, ended IS NOT NULL, result ->> 'status' FROM jobs WHERE id = %s", (j.id,)) == [(state, True, state)]
    assert db.admin("SELECT count(*) FILTER (WHERE text LIKE 'job ended: %%'), count(*) FILTER (WHERE kind = 'usage'), sum(tokens_out) FROM events WHERE job_id = %s",
                    (j.id,)) == [(1, 1, 5)]
    assert db.admin("SELECT count(*) FROM holds WHERE job_id = %s", (j.id,)) == [(0,)]
    assert files() == []


def core_takes_in():
    with store_door_switch.core_thread():
        return store_spool.take()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(store_jobrun, "RETRY", 0.0)
    monkeypatch.setattr(store_door_client, "WAIT", 0.3)


def test_store_door_runner_end_it_is_one_end_and_the_file_goes(door, tmp_path):  # noqa: F811
    j = job(tmp_path, holds=["card"])
    runs(j)
    ends(j)
    once(door, j)


def test_store_door_runner_end_the_core_is_away_and_takes_it_in_later(door, tmp_path, quick, monkeypatch):                  # noqa: F811
    j = job(tmp_path)
    runs(j)
    with monkeypatch.context() as m:
        m.setattr(store_door, "NAME", "nobody-listens")
        store_door_client.drop()
        j.update(status="running", a=1)
        ends(j)
        assert len(files()) == 2
    assert door.admin("SELECT state FROM jobs WHERE id = %s", (j.id,)) == [("starting",)]
    assert core_takes_in()["taken"] == 2
    once(door, j)
    assert door.admin("SELECT doc ->> 'a' FROM jobs WHERE id = %s", (j.id,)) == [("1",)]
    assert core_takes_in()["taken"] == 0


def test_store_door_runner_end_the_runner_hands_in_what_waited_when_the_core_is_back(door, tmp_path, quick, monkeypatch):    # noqa: F811
    j = job(tmp_path)
    runs(j)
    with monkeypatch.context() as m:
        m.setattr(store_door, "NAME", "nobody-listens")
        store_door_client.drop()
        j.update(status="running")
        assert len(files()) == 1
    ends(j)
    once(door, j)
    assert [r[0] for r in door.admin("SELECT text FROM events WHERE job_id = %s AND kind = 'state' ORDER BY id", (j.id,))][1:] == ["job running: work", "job ended: done: work"]


@pytest.mark.parametrize("when", ["before the commit", "after the commit", "after it, and the core does not say"])
def test_store_door_runner_end_a_line_that_is_cut(door, tmp_path, quick, monkeypatch, when):             # noqa: F811
    j = job(tmp_path)
    runs(j)
    real, cut = store_door_client.send, []

    def send(sock, message, *a, **kw):
        if "commit" in message and not cut:
            cut.append(1)
            if when != "before the commit":
                real(sock, message, *a, **kw)
                store_door_client.receive(sock, 10)
            sock.close()
            raise store_door_client.Cut("cut")
        return real(sock, message, *a, **kw)
    monkeypatch.setattr(store_door_client, "send", send)
    if when.endswith("say"):
        monkeypatch.setattr(store_door_client, "saved", lambda xid: (_ for _ in ()).throw(store.Down("away")))
    ends(j)
    assert cut
    if when == "after the commit":
        once(door, j)                                       # it was asked by the transaction's id
        return
    assert len(files()) == 1                                # the runner does not know: the file stays
    core_takes_in()
    once(door, j)


def test_store_door_runner_end_no_place_on_the_disk_and_the_answer_lost(door, tmp_path, quick, monkeypatch):                 # noqa: F811
    """No file can be written: the same record goes to the row again, with its number, until the core says that it has it."""
    j = job(tmp_path)
    own = runs(j)
    monkeypatch.setattr(store_spool, "_put", lambda name, data: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    real, lost = own.writer._send, []

    def send(name, *args):
        v = real(name, *args)
        if name == "record" and not lost:
            lost.append(1)
            raise store.Down("the answer is lost")
        return v
    monkeypatch.setattr(own.writer, "_send", send)
    ends(j)
    assert lost
    once(door, j)


def test_store_door_runner_end_sent_twice_and_taken_in_beside(door, tmp_path):   # noqa: F811
    j = job(tmp_path)
    key = runs(j).spool.key
    rec = signed(j, key, {"state": "done", "ended": store_spool._now().isoformat(), "result": {"status": "done", "usage": USED}},
                 [{"kind": "state", "from_role": "ccbridge", "text": "job ended: done"}])
    spool = store_spool.Spool(j.id, key)
    spool.write((7, rec[0]))
    for _ in range(3):
        call(j.id, "record", *rec)
    assert files() and core_takes_in()["taken"] == 1
    door.admin("UPDATE events SET text = 'job ended: done: work' WHERE ref = %s", (f"spool:{j.id}:7",))
    once(door, j)


def test_store_door_runner_end_a_core_that_was_started_anew(door, tmp_path, quick):                      # noqa: F811
    j = job(tmp_path)
    runs(j)
    j.update(status="running")
    for s in list(_open_lines()):
        s.close()
    ends(j)
    once(door, j)


def _open_lines():
    """The line as the core's end leaves it: dead at the caller, who learns of it with the next message."""
    s = store_door_client._here.sock
    if s is not None:
        s.shutdown(2)
    return ()


def test_store_door_runner_end_beats_lost(door, tmp_path):                       # noqa: F811
    j = job(tmp_path)
    runs(j)
    door.admin("UPDATE jobs SET state = 'lost', ended = now() WHERE id = %s", (j.id,))
    ends(j)
    once(door, j)


def test_store_door_runner_end_another_end_stays(door, tmp_path):                # noqa: F811
    j = job(tmp_path)
    runs(j)
    door.admin("UPDATE jobs SET state = 'stopped', ended = now(), result = '{\"status\": \"stopped\"}' WHERE id = %s", (j.id,))
    ends(j)
    assert door.admin("SELECT state, result ->> 'status' FROM jobs WHERE id = %s", (j.id,)) == [("stopped", "stopped")] and files() == []


def switch(value):
    door_case.set_door(config.home(), value)
    store_door_client.drop()


@pytest.mark.parametrize("first,then", [("off", "on"), ("on", "off")])
def test_store_door_runner_end_the_switch_turns_while_the_job_runs(door, tmp_path, first, then):         # noqa: F811
    j = named(job(tmp_path))
    switch(first)
    assert store_jobrun.begin(j)
    j.update(status="running", a=1)
    assert (store_jobs._own[j.id].writer._own is None) == (first == "on")
    switch(then)
    j.update(b=2)
    ends(j)
    switch("on")
    once(door, j)
    assert door.admin("SELECT doc ->> 'a', doc ->> 'b' FROM jobs WHERE id = %s", (j.id,)) == [("1", "2")]


def test_store_door_runner_end_a_board_of_an_older_version(door, tmp_path, quick, monkeypatch):          # noqa: F811
    """It knows no runner's line and takes the runner for a worker: the job goes on, its end waits in the spool for the core."""
    j = job(tmp_path)
    runs(j)

    def refuses(m, pid, person, places):
        raise store_door.store_door_worker.Refused("it descends from a ccbridge job's runner, so it is a worker's")
    monkeypatch.setattr(store_door_runner, "greeted", refuses)
    store_door_client.drop()
    ends(j)
    assert len(files()) == 1
    core_takes_in()
    once(door, j)
    with pytest.raises(orch_base.OrchestratorError):                             # what the board says is no StoreError by itself
        store_door_client._line(fresh=True)


def test_store_door_runner_end_a_file_nobody_signed_ends_nothing(door, tmp_path):                        # noqa: F811
    j = job(tmp_path)
    runs(j)
    text, _ = signed(j, b"k" * 32, {"state": "done", "ended": store_spool._now().isoformat()})
    d = store_spool.folder()
    d.mkdir(mode=0o700, exist_ok=True)
    (d / f"{j.id}-7.json").write_text(json.dumps({"job": j.id, "n": 7, "sig": "0" * 64, "body": text}))
    assert [n for n, _why in core_takes_in()["refused"]] == [f"{j.id}-7.json"]
    assert door.admin("SELECT state FROM jobs WHERE id = %s", (j.id,)) == [("starting",)]
    os.unlink(d / f"{j.id}-7.json")
